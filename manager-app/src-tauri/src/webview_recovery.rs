//! Reload a window's page when WebKit's page process dies.
//!
//! On Linux each webview draws through a separate `WebKitWebProcess`. When that
//! process crashes or is killed for memory, WebKit leaves the window blank and
//! nothing reloads it, while the backend keeps running behind an empty frame.

use tauri::plugin::{Builder, TauriPlugin};
use tauri::Runtime;

pub fn init<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("webview-recovery")
        .on_webview_ready(|webview| {
            #[cfg(target_os = "linux")]
            linux::watch(webview);
            #[cfg(not(target_os = "linux"))]
            let _ = webview;
        })
        .build()
}

#[cfg(target_os = "linux")]
mod linux {
    use std::cell::RefCell;
    use std::rc::Rc;
    use std::time::{Duration, Instant};
    use tauri::{Runtime, Webview};
    use webkit2gtk::{WebProcessTerminationReason, WebViewExt};

    /// Stop reloading after this many deaths inside `CRASH_WINDOW`, so a page that
    /// dies on every load does not spin the CPU.
    const MAX_RELOADS: usize = 3;
    const CRASH_WINDOW: Duration = Duration::from_secs(60);

    pub fn watch<R: Runtime>(webview: Webview<R>) {
        let label = webview.label().to_string();
        let result = webview.with_webview(move |platform| {
            let recent: Rc<RefCell<Vec<Instant>>> = Rc::default();
            platform.inner().connect_web_process_terminated(move |view, reason| {
                let cause = match reason {
                    WebProcessTerminationReason::Crashed => "crashed",
                    WebProcessTerminationReason::ExceededMemoryLimit => "exceeded its memory limit",
                    // The app ended it on purpose; leave it alone.
                    WebProcessTerminationReason::TerminatedByApi => return,
                    _ => "stopped",
                };
                let now = Instant::now();
                let mut recent = recent.borrow_mut();
                recent.retain(|at| now.duration_since(*at) < CRASH_WINDOW);
                if recent.len() >= MAX_RELOADS {
                    eprintln!(
                        "[Tauri] Page process for window '{label}' {cause} again; \
                         not reloading after {MAX_RELOADS} tries in {}s",
                        CRASH_WINDOW.as_secs()
                    );
                    return;
                }
                recent.push(now);
                eprintln!("[Tauri] Page process for window '{label}' {cause}; reloading the page");
                view.reload();
            });
        });
        if let Err(error) = result {
            eprintln!("[Tauri] Could not watch the page process: {error}");
        }
    }
}
