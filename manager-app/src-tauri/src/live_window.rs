//! Pop-out live viewers: one window per account (label `live-<profile id>`) showing that
//! account's browser (PC) or phone screen. Closing one only closes the view; the browser or
//! phone keeps working. Only one viewer per account exists at a time: while an account's
//! window is open, the main window shows a placeholder instead of a second stream. A phone
//! shows one Android user at a time, so it gets one live window too: opening another account
//! of the same phone replaces the older window, in its place and size.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use serde_json::json;
use tauri::{AppHandle, Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

use crate::mini_window::MAIN_LABEL;

pub const LIVE_PREFIX: &str = "live-";

/// Profile ids become window labels, which allow only a few characters.
fn valid_profile_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 96 && id.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '_' || ch == '-')
}

pub fn profile_of(label: &str) -> Option<&str> {
    label.strip_prefix(LIVE_PREFIX).filter(|id| valid_profile_id(id))
}

/// The phone (ADB serial) each open live window shows, by window label.
fn window_devices() -> &'static Mutex<HashMap<String, String>> {
    static DEVICES: OnceLock<Mutex<HashMap<String, String>>> = OnceLock::new();
    DEVICES.get_or_init(Default::default)
}

fn device_of(label: &str) -> Option<String> {
    window_devices().lock().ok()?.get(label).cloned()
}

/// Called when a live window is destroyed.
pub fn forget_window(label: &str) {
    if let Ok(mut devices) = window_devices().lock() {
        devices.remove(label);
    }
}

/// Labels of the other open live windows that show the same phone.
fn same_device_windows(app: &AppHandle, device: &str, except: &str) -> Vec<WebviewWindow> {
    let labels: Vec<String> = match window_devices().lock() {
        Ok(devices) => devices.iter().filter(|(label, serial)| *serial == device && label.as_str() != except).map(|(label, _)| label.clone()).collect(),
        Err(_) => Vec::new(),
    };
    labels.iter().filter_map(|label| app.get_webview_window(label)).collect()
}

/// Gives `next` the place, size and Keep on top of `previous`.
fn take_place_of(next: &WebviewWindow, previous: &WebviewWindow) {
    if let (Ok(position), Ok(size)) = (previous.outer_position(), previous.inner_size()) {
        let _ = next.set_size(size);
        let _ = next.set_position(position);
    }
    if previous.is_always_on_top().unwrap_or(false) {
        let _ = next.set_always_on_top(true);
    }
}

/// Opens an account's live window, or brings it forward when it is already open. `device` is
/// the phone's serial for a phone account: another live window of that phone is closed.
#[tauri::command]
pub fn open_live_window(app: AppHandle, profile_id: String, title: String, phone: bool, device: Option<String>) -> Result<(), String> {
    open_window(&app, profile_id, title, phone, device.filter(|serial| !serial.is_empty()), None)
}

fn open_window(app: &AppHandle, profile_id: String, title: String, phone: bool, device: Option<String>, keep: Option<&str>) -> Result<(), String> {
    if !valid_profile_id(&profile_id) {
        return Err("That account id can't be used for a window".into());
    }
    let label = format!("{LIVE_PREFIX}{profile_id}");
    if let (Some(serial), Ok(mut devices)) = (&device, window_devices().lock()) {
        devices.insert(label.clone(), serial.clone());
    }
    let older: Vec<WebviewWindow> = device.as_deref()
        .map(|serial| same_device_windows(app, serial, &label).into_iter().filter(|window| Some(window.label()) != keep).collect())
        .unwrap_or_default();
    if let Some(existing) = app.get_webview_window(&label) {
        for window in older {
            let _ = window.close();
        }
        let _ = existing.show();
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        return Ok(());
    }
    let (width, height, min_width, min_height) = if phone { (420.0, 860.0, 260.0, 420.0) } else { (1100.0, 760.0, 480.0, 360.0) };
    let title: String = title.chars().filter(|ch| !ch.is_control()).take(80).collect();
    let next = WebviewWindowBuilder::new(app, &label, WebviewUrl::App("index.html".into()))
        .title(if title.is_empty() { "Live view".to_string() } else { format!("{title} · live") })
        .inner_size(width, height)
        .min_inner_size(min_width, min_height)
        .resizable(true)
        .build()
        .map_err(|error| {
            forget_window(&label);
            format!("Could not open the live window: {error}")
        })?;
    if let Some(previous) = older.first() {
        take_place_of(&next, previous);
    }
    for window in older {
        let _ = window.close();
    }
    let _ = app.emit_to(MAIN_LABEL, "live-window-opened", json!({ "profileId": profile_id }));
    Ok(())
}

/// Replaces the calling live window with another account's, in the same place and size: the
/// phone switched to that account, so this window would only show a screen it no longer owns.
#[tauri::command]
pub fn switch_live_window(app: AppHandle, window: WebviewWindow, profile_id: String, title: String) -> Result<(), String> {
    if profile_of(window.label()).is_none() {
        return Err("Only a live window can switch accounts".into());
    }
    let label = format!("{LIVE_PREFIX}{profile_id}");
    if label == window.label() {
        return Ok(());
    }
    let had_window = app.get_webview_window(&label).is_some();
    open_window(&app, profile_id, title, true, device_of(window.label()), Some(window.label()))?;
    if let (false, Some(next)) = (had_window, app.get_webview_window(&label)) {
        take_place_of(&next, &window);
    }
    let _ = window.close();
    Ok(())
}

/// Accounts whose live window is open now, so a reloaded main window knows which to leave out.
#[tauri::command]
pub fn list_live_windows(app: AppHandle) -> Vec<String> {
    app.webview_windows().keys().filter_map(|label| profile_of(label).map(str::to_string)).collect()
}

/// Keeps the calling window above other apps, or stops doing so.
#[tauri::command]
pub fn set_window_on_top(window: WebviewWindow, on_top: bool) -> Result<(), String> {
    window.set_always_on_top(on_top).map_err(|error| error.to_string())
}

/// Closes the calling live window and shows the account's screen in the main window again.
#[tauri::command]
pub fn dock_live_window(app: AppHandle, window: WebviewWindow) {
    let Some(profile_id) = profile_of(window.label()).map(str::to_string) else { return };
    let _ = window.close();
    if let Some(main) = app.get_webview_window(MAIN_LABEL) {
        let _ = main.show();
        let _ = main.unminimize();
        let _ = main.set_focus();
    }
    let _ = app.emit_to(MAIN_LABEL, "mini-navigate", json!({ "page": "live", "profileId": profile_id }));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn window_labels_carry_only_safe_account_ids() {
        assert_eq!(profile_of("live-profile_005"), Some("profile_005"));
        assert_eq!(profile_of("live-"), None);
        assert_eq!(profile_of("live-../etc"), None);
        assert_eq!(profile_of("live-a b"), None);
        assert_eq!(profile_of("mini"), None);
        assert_eq!(profile_of("main"), None);
    }
}
