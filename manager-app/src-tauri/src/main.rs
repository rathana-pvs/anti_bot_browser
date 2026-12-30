use serde::Serialize;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, State};
use uuid::Uuid;

struct BackendProcess(Mutex<Option<Child>>);
struct SetupProcess(Mutex<bool>);
mod app_updates;
mod live_window;
mod mini_window;
mod reel_export;
mod reel_import;
mod setup_output;
mod webview_recovery;

#[derive(Clone)]
struct ApiSession {
    port: u16,
    token: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ApiSessionInfo {
    base_url: String,
    token: String,
}


fn suppress_console_window(_command: &mut Command) {}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupStep {
    id: String,
    title: String,
    description: String,
    status: String,
    detail: String,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct GpuCompatibility {
    host_gpu: Option<String>,
    runtime_gpu_visible: bool,
    browser_acceleration_available: bool,
    cuda_runtime_available: bool,
    runtime_install_required: bool,
    cuda_device: Option<String>,
    ocr_device: String,
    ocr_label: String,
    fallback_reason: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupSnapshot {
    platform: String,
    ready: bool,
    restart_required: bool,
    gpu: GpuCompatibility,
    steps: Vec<SetupStep>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupRunResult {
    success: bool,
    exit_code: i32,
    restart_required: bool,
    message: String,
}

fn command_succeeds(program: &str, args: &[&str]) -> bool {
    let mut command = Command::new(program);
    suppress_console_window(&mut command);
    command
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

fn command_output(program: &str, args: &[&str]) -> Option<String> {
    let mut command = Command::new(program);
    suppress_console_window(&mut command);
    let output = command
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .args(args)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let value = String::from_utf8_lossy(&output.stdout).trim().to_string();
    (!value.is_empty()).then_some(value)
}

fn container_platform_installed() -> bool {
    command_succeeds("which", &["docker"])
}


fn development_root() -> Option<PathBuf> {
    #[cfg(debug_assertions)]
    {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()?
            .parent()?
            .to_path_buf();
        if root.join("backend/main.py").is_file()
            && root.join("automation/venv/bin/uvicorn").is_file()
        {
            return Some(root);
        }
    }
    None
}

fn find_install_root(app: &AppHandle) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    // Linux desktop setup always runs from the writable payload copied into
    // the application data directory. Prefer it over paths near a locally
    // built executable; otherwise a release binary launched from target/
    // can accidentally read the source checkout's (empty) install log while
    // the real installer writes to the application-data runtime.
    if let Ok(app_data_dir) = app.path().app_data_dir() {
        candidates.push(app_data_dir.join("runtime"));
    }
    if let Ok(current) = std::env::current_dir() {
        candidates.push(current.clone());
        if current.ends_with("manager-app") {
            if let Some(parent) = current.parent() {
                candidates.push(parent.to_path_buf());
            }
        }
    }
    if let Ok(executable) = std::env::current_exe() {
        let mut current = executable.parent();
        for _ in 0..5 {
            if let Some(path) = current {
                candidates.push(path.to_path_buf());
                current = path.parent();
            }
        }
    }
    if let Ok(resource_dir) = app.path().resource_dir() {
        candidates.push(resource_dir.clone());
        candidates.push(resource_dir.join("payload"));
    }
    candidates
        .into_iter()
        .find(|path| path.join("install.sh").exists())
}

fn copy_setup_payload(
    source: &std::path::Path,
    destination: &std::path::Path,
) -> Result<(), String> {
    std::fs::create_dir_all(destination)
        .map_err(|error| format!("Could not create the application runtime directory: {error}"))?;
    for entry in std::fs::read_dir(source)
        .map_err(|error| format!("Could not read the setup payload: {error}"))?
    {
        let entry =
            entry.map_err(|error| format!("Could not read a setup payload entry: {error}"))?;
        let source_path = entry.path();
        let destination_path = destination.join(entry.file_name());
        if source_path.is_dir() {
            copy_setup_payload(&source_path, &destination_path)?;
        } else {
            // Keep the user's active/previous Brain versions; new bundled families
            // resolve to bundled_default even when absent from an older catalog.
            if source_path.file_name().and_then(|name| name.to_str()) == Some("catalog.json")
                && source_path.parent().and_then(|parent| parent.file_name()).and_then(|name| name.to_str()) == Some("brains")
                && destination_path.is_file()
            {
                continue;
            }
            std::fs::copy(&source_path, &destination_path)
                .map_err(|error| format!("Could not copy {}: {error}", source_path.display()))?;
        }
    }
    Ok(())
}

fn root_has_profiles(root: &Path) -> bool {
    let Ok(entries) = std::fs::read_dir(root.join("profiles")) else {
        return false;
    };
    entries
        .filter_map(Result::ok)
        .any(|entry| entry.path().join("config.json").is_file())
}

fn copy_user_data_tree(source: &Path, destination: &Path) -> Result<(), String> {
    if !source.exists() {
        return Ok(());
    }
    std::fs::create_dir_all(destination)
        .map_err(|error| format!("Could not create {}: {error}", destination.display()))?;
    for entry in std::fs::read_dir(source)
        .map_err(|error| format!("Could not read {}: {error}", source.display()))?
    {
        let entry = entry.map_err(|error| format!("Could not read migration entry: {error}"))?;
        let file_type = entry
            .file_type()
            .map_err(|error| format!("Could not inspect {}: {error}", entry.path().display()))?;
        let name = entry.file_name();
        // Chromium recreates these process-specific links. Copying them can
        // make a safely migrated profile look locked by an obsolete process.
        if file_type.is_symlink() || name.to_string_lossy().starts_with("Singleton") {
            continue;
        }
        let source_path = entry.path();
        let destination_path = destination.join(&name);
        if file_type.is_dir() {
            copy_user_data_tree(&source_path, &destination_path)?;
        } else if file_type.is_file() {
            std::fs::copy(&source_path, &destination_path).map_err(|error| {
                format!(
                    "Could not migrate {} to {}: {error}",
                    source_path.display(),
                    destination_path.display()
                )
            })?;
        }
    }
    Ok(())
}

fn migrate_legacy_user_data(source: &Path, destination: &Path) -> Result<bool, String> {
    let marker_dir = destination.join("data");
    let completed_marker = marker_dir.join("legacy_profile_migration_v1");
    let in_progress_marker = marker_dir.join("legacy_profile_migration_v1.in_progress");
    let resuming = in_progress_marker.is_file();
    if completed_marker.is_file()
        || ((root_has_profiles(destination) || marker_dir.join("app.sqlite3").is_file()) && !resuming)
        || !root_has_profiles(source)
    {
        return Ok(false);
    }
    std::fs::create_dir_all(&marker_dir).map_err(|error| {
        format!(
            "Could not create migration marker directory {}: {error}",
            marker_dir.display()
        )
    })?;
    // Record intent before the first profile file is copied. If the app or
    // machine stops mid-copy, the next setup run can safely resume it.
    std::fs::write(&in_progress_marker, format!("{}\n", source.display()))
        .map_err(|error| format!("Could not start profile migration: {error}"))?;
    let source_database = source.join("data/app.sqlite3");
    if source_database.is_file() {
        backup_runtime_database(&source_database, &marker_dir.join("app.sqlite3"))?;
    }
    copy_user_data_tree(&source.join("profiles"), &destination.join("profiles"))?;
    for relative in [
        "data/posting_queue.json",
        "data/manager_settings.json",
        "proxies/proxy_pool.json",
    ] {
        let source_file = source.join(relative);
        if source_file.is_file() {
            let destination_file = destination.join(relative);
            if let Some(parent) = destination_file.parent() {
                std::fs::create_dir_all(parent)
                    .map_err(|error| format!("Could not create {}: {error}", parent.display()))?;
            }
            std::fs::copy(&source_file, &destination_file)
                .map_err(|error| format!("Could not migrate {}: {error}", source_file.display()))?;
        }
    }
    copy_user_data_tree(
        &source.join("automation/brains"),
        &destination.join("automation/brains"),
    )?;
    std::fs::write(&completed_marker, format!("{}\n", source.display()))
        .map_err(|error| format!("Could not record completed profile migration: {error}"))?;
    std::fs::remove_file(&in_progress_marker)
        .map_err(|error| format!("Could not finalize profile migration: {error}"))?;
    Ok(true)
}

fn backup_runtime_database(source: &Path, destination: &Path) -> Result<(), String> {
    // Use SQLite's backup API so the destination includes committed WAL frames.
    let script = r#"
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import sys
import tempfile

source, target = (Path(arg).resolve() for arg in sys.argv[1:])
fd, temporary = tempfile.mkstemp(prefix='app.sqlite3.new-', dir=target.parent)
os.close(fd)
try:
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=5)) as original:
        with closing(sqlite3.connect(temporary)) as copy:
            original.backup(copy)
            assert copy.execute('PRAGMA journal_mode=DELETE').fetchone()[0] == 'delete'
            assert copy.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
    with open(temporary, 'rb') as stream:
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    if os.name != 'nt':
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
finally:
    Path(temporary).unlink(missing_ok=True)
"#;
    let python = if cfg!(windows) { "python" } else { "python3" };
    let result = std::process::Command::new(python)
        .arg("-I")
        .arg("-c")
        .arg(script)
        .arg(source)
        .arg(destination)
        .output()
        .map_err(|error| format!("Could not start the settings database backup: {error}"))?;
    if result.status.success() {
        Ok(())
    } else {
        Err(format!("Could not back up the settings database: {}", String::from_utf8_lossy(&result.stderr).trim()))
    }
}

fn find_legacy_data_root(destination: &Path) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    if let Some(path) = std::env::var_os("AUTOMAT_FB_LEGACY_ROOT") {
        candidates.push(PathBuf::from(path));
    }
    if let Ok(current) = std::env::current_dir() {
        candidates.extend(current.ancestors().take(7).map(Path::to_path_buf));
    }
    if let Ok(executable) = std::env::current_exe() {
        if let Some(parent) = executable.parent() {
            candidates.extend(parent.ancestors().take(7).map(Path::to_path_buf));
        }
    }
    if let Some(home) = std::env::var_os("HOME").map(PathBuf::from) {
        for relative in [
            "automat_fb-beta",
            "automat_fb",
            "Desktop/automat_fb-beta",
            "Desktop/automat_fb",
        ] {
            candidates.push(home.join(relative));
        }
    }
    candidates
        .into_iter()
        .find(|candidate| candidate != destination && root_has_profiles(candidate))
}

fn prepare_install_root(app: &AppHandle) -> Result<PathBuf, String> {
    if development_root().is_some() {
        // Development code comes from the checkout; user data keeps the same
        // persistent runtime as the packaged desktop application.
        if let Some(root) = find_install_root(app) {
            return Ok(root);
        }
    }
    let bundled_payload = app
        .path()
        .resource_dir()
        .map(|path| path.join("payload"))
        .ok()
        .filter(|path| path.join("install.sh").exists());
    if let Some(source) = bundled_payload {
        let runtime = app
            .path()
            .app_data_dir()
            .map_err(|error| format!("Could not locate the application data directory: {error}"))?
            .join("runtime");
        if let Some(legacy_root) = find_legacy_data_root(&runtime) {
            emit_setup_line(
                app,
                "system",
                &format!(
                    "Found existing profiles in {}. Migrating them into persistent app storage…",
                    legacy_root.display()
                ),
            );
            if migrate_legacy_user_data(&legacy_root, &runtime)? {
                emit_setup_line(
                    app,
                    "system",
                    "Existing profiles, browser sessions, media, queues, and settings were migrated successfully.",
                );
            }
        }
        copy_setup_payload(&source, &runtime)?;
        Ok(runtime)
    } else {
        find_install_root(app).ok_or_else(|| {
            "Installation payload was not found. Reinstall from the complete release package."
                .to_string()
        })
    }
}


fn manager_api_port() -> u16 {
    std::env::var("MANAGER_API_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(3001)
}

fn choose_loopback_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|listener| listener.local_addr())
        .map(|address| address.port())
        .unwrap_or(3001)
}

fn backend_is_running_on_port(port: u16) -> bool {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&address, Duration::from_millis(250)).is_ok()
}

fn backend_is_running() -> bool {
    backend_is_running_on_port(manager_api_port())
}


// Attach to a separately managed worker backend without taking ownership of it.
// The descriptor contains only the local API token, never the cloud credential.
fn valid_local_session_token(token: &str) -> bool {
    // Desktop sessions use a UUID (128 bits); the standalone service uses
    // token_hex(32) (256 bits). Both are valid authenticated local sessions.
    matches!(token.len(), 32 | 64) && token.bytes().all(|c| c.is_ascii_hexdigit())
}

fn worker_service_session(app: &AppHandle) -> Option<ApiSession> {
    let mut candidates = Vec::new();
    if let Ok(path) = std::env::var("WORKER_SERVICE_SESSION_FILE") {
        candidates.push(PathBuf::from(path));
    }
    if let Some(root) = find_install_root(app) {
        candidates.push(root.join("data/worker-service-session.json"));
    }
    if let Ok(root) = std::env::current_dir() {
        candidates.push(root.join("data/worker-service-session.json"));
        if root.ends_with("manager-app") {
            if let Some(parent) = root.parent() {
                candidates.push(parent.join("data/worker-service-session.json"));
            }
        }
    }
    for path in candidates {
        let metadata = match std::fs::symlink_metadata(&path) {
            Ok(value) if value.is_file() && !value.file_type().is_symlink() => value,
            _ => continue,
        };
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if metadata.permissions().mode() & 0o077 != 0 {
                continue;
            }
        }
        let Ok(content) = std::fs::read_to_string(&path) else { continue };
        let Ok(value) = serde_json::from_str::<serde_json::Value>(&content) else { continue };
        let Some(port) = value.get("port").and_then(|v| v.as_u64()).filter(|v| *v > 0 && *v <= 65535) else { continue };
        let Some(token) = value.get("token").and_then(|v| v.as_str()).filter(|v| valid_local_session_token(v)) else { continue };
        let address = SocketAddr::from(([127, 0, 0, 1], port as u16));
        let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(500)) else { continue };
        let _ = stream.set_read_timeout(Some(Duration::from_secs(1)));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(1)));
        let request = format!("GET /api/worker/status HTTP/1.0\r\nHost: 127.0.0.1\r\nX-Manager-Token: {token}\r\nConnection: close\r\n\r\n");
        if stream.write_all(request.as_bytes()).is_err() { continue; }
        let mut response = String::new();
        if stream.take(65536).read_to_string(&mut response).is_err() { continue; }
        if !response.starts_with("HTTP/1.0 200") && !response.starts_with("HTTP/1.1 200") { continue; }
        let Some(body) = response.split("\r\n\r\n").nth(1) else { continue };
        if serde_json::from_str::<serde_json::Value>(body).ok().and_then(|v| v.get("enabled").and_then(|v| v.as_bool())) == Some(true) {
            return Some(ApiSession { port: port as u16, token: token.to_string() });
        }
    }
    None
}





#[tauri::command]
fn get_api_session(state: State<'_, ApiSession>) -> ApiSessionInfo {
    ApiSessionInfo {
        base_url: format!("http://127.0.0.1:{}", state.port),
        token: state.token.clone(),
    }
}

const PROXY_LIST_FILENAME: &str = "selected_proxies.txt";

fn safe_support_filename(filename: &str) -> String {
    let basename = Path::new(filename)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("automat_fb_support.zip");
    let mut safe: String = basename
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || matches!(ch, '.' | '-' | '_') {
                ch
            } else {
                '_'
            }
        })
        .collect();
    if safe.is_empty() || safe == "." || safe == ".." {
        safe = "automat_fb_support.zip".to_string();
    }
    if !safe.to_ascii_lowercase().ends_with(".zip") {
        safe.push_str(".zip");
    }
    safe
}

fn available_download_path(downloads_dir: &Path, filename: &str) -> PathBuf {
    let initial = downloads_dir.join(filename);
    if !initial.exists() {
        return initial;
    }
    let path = Path::new(filename);
    let stem = path.file_stem().and_then(|value| value.to_str()).unwrap_or("automat_fb_support");
    let extension = path.extension().and_then(|value| value.to_str()).unwrap_or("zip");
    for index in 1..10_000 {
        let candidate = downloads_dir.join(format!("{stem} ({index}).{extension}"));
        if !candidate.exists() {
            return candidate;
        }
    }
    downloads_dir.join(format!("{stem}-{}.{}", Uuid::new_v4().simple(), extension))
}

fn save_to_downloads(app: &AppHandle, filename: &str, bytes: &[u8]) -> Result<String, String> {
    let downloads_dir = app
        .path()
        .download_dir()
        .or_else(|_| app.path().home_dir().map(|home| home.join("Downloads")))
        .map_err(|_| "Could not locate the Downloads folder.".to_string())?;
    std::fs::create_dir_all(&downloads_dir)
        .map_err(|error| format!("Could not create the Downloads folder: {error}"))?;
    let destination = available_download_path(&downloads_dir, filename);
    std::fs::write(&destination, bytes)
        .map_err(|error| format!("Could not save {filename}: {error}"))?;
    Ok(destination.display().to_string())
}

#[tauri::command]
fn save_support_bundle(app: AppHandle, filename: String, bytes: Vec<u8>) -> Result<String, String> {
    if bytes.is_empty() {
        return Err("The generated support ZIP was empty.".to_string());
    }
    save_to_downloads(&app, &safe_support_filename(&filename), &bytes)
}

#[tauri::command]
fn save_proxy_list(app: AppHandle, contents: String) -> Result<String, String> {
    if contents.is_empty() {
        return Err("No proxies to export.".to_string());
    }
    save_to_downloads(&app, PROXY_LIST_FILENAME, contents.as_bytes())
}



fn gpu_compatibility(
    host_gpu: Option<String>,
    runtime_gpu: Option<String>,
    browser_acceleration_available: bool,
    cuda_device: Option<String>,
    runtime_install_required: bool,
) -> GpuCompatibility {
    let runtime_gpu_visible = runtime_gpu.is_some();
    let cuda_runtime_available = cuda_device.is_some();
    let fallback_reason = if runtime_install_required {
        Some("The selected OCR runtime package must be installed during setup.".into())
    } else if cuda_runtime_available {
        None
    } else if runtime_gpu_visible {
        Some("GPU detected, but the selected OCR CUDA runtime is unavailable; OCR will use CPU.".into())
    } else {
        Some(
            "No compatible NVIDIA GPU is visible to the automation runtime; OCR will use CPU."
                .into(),
        )
    };
    GpuCompatibility {
        host_gpu: host_gpu.or_else(|| runtime_gpu.clone()),
        runtime_gpu_visible,
        browser_acceleration_available,
        cuda_runtime_available,
        runtime_install_required,
        cuda_device,
        ocr_device: if cuda_runtime_available {
            "cuda"
        } else {
            "cpu"
        }
        .into(),
        ocr_label: if cuda_runtime_available {
            "NVIDIA GPU"
        } else {
            "CPU"
        }
        .into(),
        fallback_reason,
    }
}


fn detect_gpu_compatibility(
    root: Option<&PathBuf>,
    runtime_ready: bool,
) -> GpuCompatibility {
    let runtime_gpu = command_output(
        "bash",
        &[
            "-lc",
            "nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1",
        ],
    );
    let browser_acceleration_available = command_succeeds(
        "bash",
        &[
            "-lc",
            "(test -d /dev/dri && find /dev/dri -mindepth 1 -maxdepth 1 -print -quit | grep -q .)",
        ],
    );
    let ocr_probe = if runtime_ready {
        root.and_then(|path| {
            let python = path.join("automation/venv/bin/python");
            let python = python.to_str()?;
            let probe = path.join("automation/probe_ocr_runtime.py");
            let probe = probe.to_str()?;
            command_output(
                "timeout",
                &[
                    "20",
                    python,
                    probe,
                ],
            )
        })
    } else {
        None
    };
    let mut probe_lines = ocr_probe.as_deref().unwrap_or("").lines();
    let ocr_version = probe_lines.next().filter(|value| !value.trim().is_empty());
    let cuda_device = probe_lines
        .next()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned);
    let cuda_fallback_recorded = root
        .and_then(|path| std::fs::read_to_string(path.join("data/torch_runtime.json")).ok())
        .and_then(|contents| serde_json::from_str::<serde_json::Value>(&contents).ok())
        .and_then(|value| {
            value
                .get("cuda_attempted")
                .and_then(|entry| entry.as_bool())
        })
        .unwrap_or(false);
    let runtime_install_required = runtime_ready
        && (ocr_version.is_none()
            || (runtime_gpu.is_some() && cuda_device.is_none() && !cuda_fallback_recorded
                && !ocr_version.unwrap_or("").starts_with("paddleocr-")));
    gpu_compatibility(
        runtime_gpu.clone(),
        runtime_gpu,
        browser_acceleration_available,
        cuda_device,
        runtime_install_required,
    )
}


fn markers_match(root: &Path, expected: &str, installed: &str) -> bool {
    let expected = std::fs::read_to_string(root.join(expected)).unwrap_or_default();
    let installed = std::fs::read_to_string(root.join(installed)).unwrap_or_default();
    !expected.trim().is_empty() && expected.trim() == installed.trim()
}

/// The installed dependencies serve this app's code: either setup ran for this exact version, or it
/// ran for a release whose dependency inputs (install.sh, requirements, bootstrap scripts, browser
/// image) are identical, so this update only changed code, which every start copies in.
fn runtime_version_current(root: &Path) -> bool {
    markers_match(root, "VERSION", "data/runtime-installed-version")
        || (root.join("data/runtime-installed-version").is_file()
            && markers_match(root, "RUNTIME_DEPENDENCIES", "data/runtime-installed-dependencies"))
}

fn setup_state(root: Option<&PathBuf>) -> (bool, bool, bool, bool, bool) {
    let system_ready = std::fs::read_to_string("/etc/os-release")
        .map(|contents| debian_family(&contents))
        .unwrap_or(false);
    let platform_ready = command_succeeds("docker", &["info"]);
    let image_ready = platform_ready
        && command_succeeds("docker", &["image", "inspect", "isolated-chrome:latest"]);
    let runtime_ready = root
        .map(|path| path.join("automation/venv/bin/python").exists()
            && (development_root().is_some() || runtime_version_current(path)))
        .unwrap_or(false);
    let configuration_ready = root.is_some_and(|path| runtime_configuration_present(path));
    (
        system_ready,
        platform_ready,
        runtime_ready,
        image_ready,
        configuration_ready,
    )
}

fn runtime_configuration_present(root: &Path) -> bool {
    root.join("data/app.sqlite3").is_file()
        || (root.join("data/manager_settings.json").is_file()
            && root.join("proxies/proxy_pool.json").is_file())
}

/// Ubuntu, Debian, or a system based on them (Linux Mint, Pop!_OS, Zorin...).
fn debian_family(os_release: &str) -> bool {
    os_release.lines().any(|line| {
        let Some((key, value)) = line.split_once('=') else { return false };
        (key == "ID" || key == "ID_LIKE")
            && value
                .trim_matches('"')
                .split_whitespace()
                .any(|name| name == "ubuntu" || name == "debian")
    })
}

fn setup_snapshot(app: &AppHandle) -> SetupSnapshot {
    let root = find_install_root(app);
    let (system_ready, platform_ready, runtime_ready, image_ready, configuration_ready) =
        setup_state(root.as_ref());
    let gpu = detect_gpu_compatibility(root.as_ref(), runtime_ready);
    let gpu_ready = system_ready && runtime_ready && !gpu.runtime_install_required;
    let gpu_detail = if !runtime_ready {
        "GPU compatibility will be verified after the automation runtime is installed".to_string()
    } else if gpu.runtime_install_required {
        "Compatible GPU/OCR packages will be installed and verified during setup".to_string()
    } else {
        let host = gpu
            .host_gpu
            .as_deref()
            .unwrap_or("No host GPU name reported");
        let browser = if gpu.browser_acceleration_available {
            "browser hardware acceleration available"
        } else {
            "browser will use software rendering when hardware acceleration is unavailable"
        };
        let ocr = if gpu.cuda_runtime_available {
            format!(
                "OCR uses CUDA ({})",
                gpu.cuda_device.as_deref().unwrap_or("NVIDIA GPU")
            )
        } else {
            "OCR uses the CPU fallback".to_string()
        };
        format!("{host} · {browser} · {ocr}")
    };
    // Backend startup is asynchronous and can still be warming when the UI
    // asks for setup status. Installed-component verification must not force
    // the user through Setup Center on every normal launch.
    let verification_ready = platform_ready && runtime_ready && image_ready && configuration_ready;
    let platform_installed = container_platform_installed();
    let status = |ready: bool, waiting: bool| {
        if ready {
            "ready"
        } else if waiting {
            "waiting"
        } else {
            "action_required"
        }
    };
    let steps = vec![
        SetupStep {
            id: "system".into(),
            title: "System check".into(),
            description: "Operating system and required platform features".into(),
            status: status(system_ready, false).into(),
            detail: if system_ready {
                "Supported system detected"
            } else {
                "System setup is required"
            }
            .into(),
        },
        SetupStep {
            id: "platform".into(),
            title: "Docker Engine".into(),
            description: "Isolated container platform for browser profiles".into(),
            status: status(platform_ready, !system_ready).into(),
            detail: if platform_ready {
                "Container engine is running"
            } else if platform_installed {
                "Docker is installed but is not running"
            } else {
                "Install and configure the container platform"
            }
            .into(),
        },
        SetupStep {
            id: "runtime".into(),
            title: "Application runtime".into(),
            description: "Private automation runtime and application services".into(),
            status: status(runtime_ready, !platform_ready).into(),
            detail: if runtime_ready {
                "Automation runtime is installed"
            } else {
                "Runtime installation is required"
            }
            .into(),
        },
        SetupStep {
            id: "gpu".into(),
            title: "GPU compatibility".into(),
            description: "Host graphics, browser acceleration, and CUDA OCR"
                .into(),
            status: status(gpu_ready, !runtime_ready).into(),
            detail: gpu_detail,
        },
        SetupStep {
            id: "browser".into(),
            title: "Browser environment".into(),
            description: "Isolated Chrome image and visual automation tools".into(),
            status: status(image_ready, !platform_ready).into(),
            detail: if image_ready {
                "Browser image is available"
            } else {
                "Browser image must be downloaded or built"
            }
            .into(),
        },
        SetupStep {
            id: "configuration".into(),
            title: "Recommended configuration".into(),
            description: "Safe resource, queue, storage, and proxy defaults".into(),
            status: status(configuration_ready, !runtime_ready).into(),
            detail: if configuration_ready {
                "Recommended defaults are applied"
            } else {
                "Default configuration must be created"
            }
            .into(),
        },
        SetupStep {
            id: "verification".into(),
            title: "Final verification".into(),
            description: "Backend, Docker, browser image, and local connectivity".into(),
            status: status(verification_ready, !(runtime_ready && image_ready)).into(),
            detail: if verification_ready {
                "Installed components are verified; application services start automatically"
            } else {
                "Final system test is pending"
            }
            .into(),
        },
    ];
    let ready = steps.iter().all(|step| step.status == "ready");
    SetupSnapshot {
        platform: "linux".into(),
        ready,
        restart_required: false,
        gpu,
        steps,
    }
}

#[tauri::command]
async fn get_setup_status(app: AppHandle) -> Result<SetupSnapshot, String> {
    tauri::async_runtime::spawn_blocking(move || setup_snapshot(&app))
        .await
        .map_err(|error| format!("Setup status worker failed: {error}"))
}

fn emit_setup_line(app: &AppHandle, stream: &str, line: &str) {
    let _ = app.emit(
        "setup-log",
        serde_json::json!({ "stream": stream, "message": line }),
    );
}

fn setup_log(app: &AppHandle) -> Vec<String> {

    let Some(root) = find_install_root(app) else {
        return Vec::new();
    };
    let Ok(contents) = std::fs::read_to_string(root.join("data/install.log")) else {
        return Vec::new();
    };
    let mut lines: Vec<String> = contents
        .lines()
        .rev()
        .take(500)
        .map(str::to_owned)
        .collect();
    lines.reverse();
    lines
}

fn reset_setup_log(app: &AppHandle) {

    if let Some(root) = find_install_root(app) {
        let data_dir = root.join("data");
        let _ = std::fs::create_dir_all(&data_dir);
        let _ = std::fs::write(data_dir.join("install.log"), "");
    }
}

#[tauri::command]
async fn get_setup_log(app: AppHandle) -> Result<Vec<String>, String> {
    tauri::async_runtime::spawn_blocking(move || setup_log(&app))
        .await
        .map_err(|error| format!("Setup log worker failed: {error}"))
}

// Installer changes code used by the backend. Refuse to interrupt active work.
fn tasks_block_runtime_install(tasks: &serde_json::Value) -> Result<bool, String> {
    let records = tasks.as_object().ok_or("Could not verify active automation. Try again after services recover.")?;
    Ok(records.values().any(|task| {
        task.get("lifecycle_active").and_then(|value| value.as_bool()) == Some(true)
            || matches!(task.get("status").and_then(|value| value.as_str()), Some("running" | "preparing" | "publishing"))
    }))
}

fn verify_runtime_install_idle() -> Result<(), String> {
    if !backend_is_running() { return Ok(()); }
    let token = std::env::var("MANAGER_API_TOKEN").map_err(|_| "Could not verify active work. Restart the app before installing.")?;
    let address = SocketAddr::from(([127, 0, 0, 1], manager_api_port()));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(2)).map_err(|_| "Could not check active work.")?;
    stream.set_read_timeout(Some(Duration::from_secs(5))).map_err(|_| "Could not check active work.")?;
    stream.set_write_timeout(Some(Duration::from_secs(2))).map_err(|_| "Could not check active work.")?;
    let request = format!("GET /api/automation/tasks HTTP/1.0\r\nHost: 127.0.0.1\r\nX-Manager-Token: {token}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes()).map_err(|_| "Could not check active work.")?;
    let mut response = String::new();
    stream.take(2_000_000).read_to_string(&mut response).map_err(|_| "Could not check active work.")?;
    if !response.starts_with("HTTP/1.0 200 ") && !response.starts_with("HTTP/1.1 200 ") {
        return Err("Could not verify active work. Restart the app before installing.".into());
    }
    let body = response.split_once("\r\n\r\n").ok_or("Invalid service response.")?.1;
    let tasks = serde_json::from_str(body).map_err(|_| "Could not verify active automation.")?;
    if tasks_block_runtime_install(&tasks)? {
        return Err("Wait for running automation and Live broadcasts to finish, then install the runtime.".into());
    }
    Ok(())
}

#[tauri::command]
async fn run_setup(
    app: AppHandle,
    state: tauri::State<'_, SetupProcess>,
    backend_state: tauri::State<'_, BackendProcess>,
    repair: bool,
) -> Result<SetupRunResult, String> {
    if std::env::var("WORKER_SERVICE_ATTACHED").as_deref() == Ok("1") {
        return Err("Stop the independently managed worker service, then reopen the app before installing or repairing its runtime.".into());
    }
    {
        let mut running = state
            .0
            .lock()
            .map_err(|_| "Setup state is unavailable".to_string())?;
        if *running {
            return Err("Setup is already running".into());
        }
        *running = true;
    }
    let setup_app = app.clone();
    let mut result = match tauri::async_runtime::spawn_blocking(move || {
        reset_setup_log(&setup_app);
        verify_runtime_install_idle()?;
        let backend = setup_app.state::<BackendProcess>();
        let mut owned = backend.0.lock().map_err(|_| "Backend state is unavailable.")?;
        if let Some(mut child) = owned.take() {
            emit_setup_line(&setup_app, "system", "Stopping application services before updating the runtime…");
            terminate_backend(&mut child);
        }
        drop(owned);
        if backend_is_running() {
            return Err("Stop the separately running backend before installing its runtime.".into());
        }
        run_setup_process(&setup_app, repair)
    })
    .await
    {
        Ok(result) => result,
        Err(error) => Err(format!("Setup worker failed: {error}")),
    };
    if result.as_ref().map(|value| value.success).unwrap_or(false) {
        let should_spawn_backend = !backend_is_running();

        if should_spawn_backend {
            if let Some(child) = spawn_backend(&app) {
                if let Ok(mut backend) = backend_state.0.lock() {
                    *backend = Some(child);
                }
            }
        }
        let wait_app = app.clone();
        let backend_ready = tauri::async_runtime::spawn_blocking(move || {
            for attempt in 1..=15 {
                if backend_is_running() {
                    emit_setup_line(&wait_app, "system", "Application services are ready.");
                    return true;
                }
                if attempt % 5 == 0 {
                    emit_setup_line(
                        &wait_app,
                        "system",
                        &format!("Waiting for application services… {attempt}/15"),
                    );
                }
                std::thread::sleep(Duration::from_secs(1));
            }
            backend_is_running()
        })
        .await
        .unwrap_or(false);
        if !backend_ready {
            emit_setup_line(
                &app,
                "stderr",
                "Application service failed to start. Review the backend messages above.",
            );
            result = Ok(SetupRunResult {
                success: false,
                exit_code: 1,
                restart_required: false,
                message:
                    "Application service failed to start. Review the activity log and run repair."
                        .into(),
            });
        }
    }
    if let Ok(mut running) = state.0.lock() {
        *running = false;
    }
    result
}

fn start_container_platform(app: &AppHandle) -> Result<(), String> {
    if !container_platform_installed() {
        return Err("Docker is not installed. Run installation and repair instead.".into());
    }
    emit_setup_line(app, "system", "Starting Docker service…");
    let status = Command::new("pkexec")
        .args(["systemctl", "start", "docker"])
        .status()
        .map_err(|error| format!("Could not request Docker startup: {error}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(
            "Docker service did not start. Check the activity log and system service status."
                .into(),
        )
    }
}


fn recover_services_process(app: &AppHandle) -> Result<(SetupRunResult, Option<Child>), String> {
    let (_, platform_ready, _, _, _) = setup_state(find_install_root(app).as_ref());
    if !platform_ready {
        start_container_platform(app)?;
        for attempt in 1..=30 {
            let (_, ready, _, _, _) = setup_state(find_install_root(app).as_ref());
            if ready {
                emit_setup_line(app, "system", "Docker is ready.");
                break;
            }
            if attempt % 5 == 0 {
                emit_setup_line(app, "system", &format!("Waiting for Docker… {attempt}/30"));
            }
            std::thread::sleep(Duration::from_secs(2));
        }
    }
    let (_, platform_ready, _, _, _) = setup_state(find_install_root(app).as_ref());
    let mut backend_child = None;
    if platform_ready && !backend_is_running() {
        emit_setup_line(app, "system", "Starting application services…");
        backend_child = spawn_backend(app);
        for _ in 0..15 {
            if backend_is_running() {
                break;
            }
            std::thread::sleep(Duration::from_secs(1));
        }
    }
    let success = platform_ready && backend_is_running();
    Ok((
        SetupRunResult {
            success,
            exit_code: if success { 0 } else { 1 },
            restart_required: false,
            message: if success {
                "Required services are running".into()
            } else {
                "Application service did not start. Review the activity log, then run repair."
                    .into()
            },
        },
        backend_child,
    ))
}

#[tauri::command]
async fn recover_services(
    app: AppHandle,
    backend_state: tauri::State<'_, BackendProcess>,
) -> Result<SetupRunResult, String> {
    if std::env::var("WORKER_SERVICE_ATTACHED").as_deref() == Ok("1") {
        return Err("Restart the worker through its service manager; the desktop does not own it.".into());
    }
    let recovery_app = app.clone();
    let (result, backend_child) =
        tauri::async_runtime::spawn_blocking(move || recover_services_process(&recovery_app))
            .await
            .map_err(|error| format!("Service recovery worker failed: {error}"))??;
    if let Some(child) = backend_child {
        if let Ok(mut backend) = backend_state.0.lock() {
            *backend = Some(child);
        }
    }
    Ok(result)
}

fn run_setup_process(app: &AppHandle, repair: bool) -> Result<SetupRunResult, String> {
    let root = prepare_install_root(app)?;
    let mode = if repair { "repair" } else { "install" };
    emit_setup_line(
        app,
        "system",
        &format!("Starting {mode} from {}", root.display()),
    );


    let mut command = {
        let script = root.join("install.sh");
        let mode_arg = format!("--{mode}");
        let mut command = Command::new("bash");
        // AppImage/PyInstaller launchers can set these to their bundled Python
        // runtime. The setup script intentionally uses the host's `python3`
        // to create a persistent venv, so inheriting the bundle paths makes
        // that interpreter fail before startup (for example, it cannot import
        // the standard `encodings` module).
        command.env_remove("PYTHONHOME").env_remove("PYTHONPATH");
        command.args([
            script.to_string_lossy().as_ref(),
            &mode_arg,
            "--non-interactive",
            "--desktop",
        ]);
        command
    };

    let mut child = command
        .current_dir(&root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| format!("Could not start setup: {error}"))?;
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let output = Arc::new(Mutex::new(setup_output::SetupOutput::default()));
    let stdout_output = Arc::clone(&output);
    let stderr_output = Arc::clone(&output);
    let stdout_app = app.clone();
    let stdout_thread = std::thread::spawn(move || {
        if let Some(stdout) = stdout {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Ok(mut output) = stdout_output.lock() {
                    output.record(&line);
                }
                emit_setup_line(&stdout_app, "stdout", &line);
            }
        }
    });
    let stderr_app = app.clone();
    let stderr_thread = std::thread::spawn(move || {
        if let Some(stderr) = stderr {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                if let Ok(mut output) = stderr_output.lock() {
                    output.record(&line);
                }
                emit_setup_line(&stderr_app, "stderr", &line);
            }
        }
    });
    let exit = child
        .wait()
        .map_err(|error| format!("Setup process failed: {error}"))?;
    let _ = stdout_thread.join();
    let _ = stderr_thread.join();
    let code = exit.code().unwrap_or(-1);
    let restart_required = matches!(code, 10 | 11 | 12);
    let output = output.lock().map_err(|_| "Setup output is unavailable.")?;
    let verified_complete = !restart_required && output.completed();
    let success = exit.success() || verified_complete;
    if !exit.success() && verified_complete {
        emit_setup_line(
            app,
            "system",
            &format!(
                "Setup reported exit code {code}, but its completion check passed; treating the run as successful."
            ),
        );
    }
    Ok(SetupRunResult {
        success,
        exit_code: if success { 0 } else { code },
        restart_required,
        message: if success {
            "Setup completed successfully".into()
        } else if restart_required {
            "A restart or external action is required before setup can continue".into()
        } else {
            output.failure_message(code)
        },
    })
}


fn find_backend_binary(app: &AppHandle) -> Option<PathBuf> {
    let binary_name = "backend_server";

    // 1. Check in same folder as current executable
    if let Ok(exe_path) = std::env::current_exe() {
        if let Some(exe_dir) = exe_path.parent() {
            let candidate = exe_dir.join(binary_name);
            if candidate.exists() {
                return Some(candidate);
            }
            let candidate = exe_dir.join("binaries").join(binary_name);
            if candidate.exists() {
                return Some(candidate);
            }
            let candidate = exe_dir.join("resources").join(binary_name);
            if candidate.exists() {
                return Some(candidate);
            }
        }
    }

    // 2. Check in app resource dir (Tauri bundle)
    if let Ok(res_dir) = app.path().resource_dir() {
        let candidate = res_dir.join(binary_name);
        if candidate.exists() {
            return Some(candidate);
        }
        let candidate = res_dir.join("binaries").join(binary_name);
        if candidate.exists() {
            return Some(candidate);
        }
        let candidate = res_dir.join("resources").join(binary_name);
        if candidate.exists() {
            return Some(candidate);
        }
    }

    // 3. Check relative to current working directory
    let cwd_candidate = PathBuf::from("binaries").join(binary_name);
    if cwd_candidate.exists() {
        return Some(cwd_candidate);
    }
    let cwd_src_tauri = PathBuf::from("src-tauri")
        .join("binaries")
        .join(binary_name);
    if cwd_src_tauri.exists() {
        return Some(cwd_src_tauri);
    }

    None
}

#[allow(unused_variables)]
fn configure_backend_lifetime(command: &mut Command) {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::process::CommandExt;
        let parent = std::process::id() as libc::pid_t;
        // Tauri's dev watcher can kill the desktop without delivering a window
        // close event. Stop its owned backend too, leaving independent workers alone.
        unsafe {
            command.pre_exec(move || {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) != 0 {
                    return Err(std::io::Error::last_os_error());
                }
                if libc::getppid() != parent {
                    return Err(std::io::Error::other("desktop exited before backend startup"));
                }
                Ok(())
            });
        }
    }
}

/// Dev mode skips the runtime version check, so a branch's new package would otherwise only
/// surface as an import error during a job. Runs beside the startup so it never delays the app.
fn sync_development_requirements(code_root: &Path, runtime_root: &Path) {
    let script = code_root.join("automation/sync_dev_requirements.py");
    let mut pythons = vec![runtime_root.join("automation/venv/bin/python")];
    pythons.push(code_root.join("automation/venv/bin/python"));
    pythons.dedup();
    for python in pythons.into_iter().filter(|python| python.exists()) {
        let mut command = Command::new(python);
        command.arg(&script).stdin(Stdio::null());
        std::thread::spawn(move || {
            let _ = command.status();
        });
    }
}

#[allow(unused_variables)]
fn spawn_backend(app: &AppHandle) -> Option<Child> {
    if std::env::var("WORKER_SERVICE_ATTACHED").as_deref() == Ok("1") {
        return None;
    }
    if development_root().is_none() {
        if let Some(root) = find_install_root(app) {
            if !runtime_version_current(&root) {
                println!("[Tauri] Runtime setup is required for this app version; services are deferred.");
                return None;
            }
        }
    }

    if let Some(binary_path) = development_root()
        .is_none()
        .then(|| find_backend_binary(app))
        .flatten()
    {
        println!("[Tauri] Starting backend server from {:?}", binary_path);
        let mut cmd = Command::new(&binary_path);
        configure_backend_lifetime(&mut cmd);
        cmd.env("PORT", manager_api_port().to_string());
        if let Some(root) = find_install_root(app) {
            // A frozen Python sidecar resolves __file__ inside PyInstaller's
            // temporary extraction directory. Hand it the persistent runtime
            // explicitly so profiles and automation assets survive restarts.
            cmd.current_dir(&root).env("AUTOMAT_FB_ROOT", &root);
        } else {
            eprintln!(
                "[Tauri] Persistent application runtime was not found; backend data paths may be unavailable."
            );
        }
        if let Ok(token) = std::env::var("MANAGER_API_TOKEN") {
            cmd.env("MANAGER_API_TOKEN", token);
        }

        match cmd.spawn() {
            Ok(child) => {
                println!(
                    "[Tauri] Backend server started successfully (pid: {})",
                    child.id()
                );
                Some(child)
            }
            Err(e) => {
                eprintln!("[Tauri] Failed to spawn backend binary: {}", e);
                None
            }
        }
    } else {
        if let Some(root) = find_install_root(app) {
            let code_root = development_root().unwrap_or_else(|| root.clone());
            let uvicorn = code_root.join("automation/venv/bin/uvicorn");
            if uvicorn.exists() {
                println!("[Tauri] Starting Python backend from {}", code_root.display());
                println!("[Tauri] Using persistent runtime {}", root.display());
                if development_root().is_some() {
                    sync_development_requirements(&code_root, &root);
                }
                let port = manager_api_port().to_string();
                let mut command = Command::new(uvicorn);
                configure_backend_lifetime(&mut command);
                command
                    .args(["backend.main:app", "--host", "127.0.0.1", "--port", &port])
                    .current_dir(&code_root)
                    .env("PORT", &port)
                    .env("PYTHONPATH", &code_root)
                    .env("AUTOMAT_FB_ROOT", &root);
                if let Ok(token) = std::env::var("MANAGER_API_TOKEN") {
                    command.env("MANAGER_API_TOKEN", token);
                }
                return command.spawn().ok();
            }
        }
        println!("[Tauri] No backend runtime was found. Setup is required.");
        None
    }
}

fn terminate_backend(child: &mut Child) {
    {
        let pid = child.id().to_string();
        let _ = Command::new("kill")
            .args(["-TERM", &pid])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        for _ in 0..25 {
            if matches!(child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn main() {
    let api_session = ApiSession {
        port: choose_loopback_port(),
        token: Uuid::new_v4().simple().to_string(),
    };
    std::env::set_var("MANAGER_API_PORT", api_session.port.to_string());
    std::env::set_var("MANAGER_API_TOKEN", &api_session.token);

    tauri::Builder::default()
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(webview_recovery::init())
        .manage(app_updates::AppUpdates::default())
        .manage(SetupProcess(Mutex::new(false)))
        .invoke_handler(tauri::generate_handler![
            get_api_session,
            save_support_bundle,
            save_proxy_list,
            reel_export::export_reel_video,
            reel_export::export_reel_photo,
            reel_import::pick_reel_audio,
            reel_import::pick_reel_audios,
            reel_import::pick_reel_images,
            reel_import::pick_folder,
            get_setup_status,
            get_setup_log,
            run_setup,
            recover_services,
            app_updates::check_app_update,
            app_updates::download_app_update,
            app_updates::install_app_update,
            app_updates::app_update_version,
            app_updates::latest_app_version,
            mini_window::open_mini_window,
            mini_window::show_main_window,
            mini_window::dock_mini_window,
            mini_window::set_mini_on_top,
            mini_window::set_mini_height,
            live_window::open_live_window,
            live_window::switch_live_window,
            live_window::list_live_windows,
            live_window::set_window_on_top,
            live_window::dock_live_window
        ])
        .setup(|app| {
            let handle = app.handle();
            if let Some(session) = worker_service_session(handle) {
                std::env::set_var("MANAGER_API_PORT", session.port.to_string());
                std::env::set_var("MANAGER_API_TOKEN", &session.token);
                std::env::set_var("WORKER_SERVICE_ATTACHED", "1");
                app.manage(session);
                app.manage(BackendProcess(Mutex::new(None)));
                println!("[Tauri] Attached to the independently managed worker service");
                return Ok(());
            }
            app.manage(ApiSession {
                port: manager_api_port(),
                token: std::env::var("MANAGER_API_TOKEN").unwrap_or_default(),
            });
            // Refresh bundled application code before launching the backend. User data
            // (profiles, browser sessions, queues, and settings) lives outside the
            // bundled payload and is preserved by copy_setup_payload.
            if let Err(error) = prepare_install_root(handle) {
                eprintln!("[Tauri] Failed to refresh the private application runtime: {error}");
            }
            let child = spawn_backend(handle);
            app.manage(BackendProcess(Mutex::new(child)));
            Ok(())
        })
        .on_window_event(|window, event| {
            if mini_window::handle_window_event(window, event) {
                return;
            }
            if let tauri::WindowEvent::Destroyed = event {
                // When main window is destroyed, terminate the backend server process
                if window.label() == "main" {
                    if std::env::var("WORKER_SERVICE_ATTACHED").as_deref() == Ok("1") {
                        return;
                    }
                    if let Some(state) = window.try_state::<BackendProcess>() {
                        if let Ok(mut lock) = state.0.lock() {
                            if let Some(mut child) = lock.take() {
                                println!("[Tauri] Shutting down backend server...");
                                terminate_backend(&mut child);
                            }
                        }
                    }
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn configuration_accepts_sqlite_settings_after_cutover() {
        let root = std::env::temp_dir().join(format!("automat-settings-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("data")).unwrap();
        std::fs::create_dir_all(root.join("proxies")).unwrap();
        std::fs::write(root.join("proxies/proxy_pool.json"), "[]").unwrap();
        assert!(!runtime_configuration_present(&root));
        std::fs::write(root.join("data/manager_settings.json"), "{}").unwrap();
        assert!(runtime_configuration_present(&root));
        std::fs::remove_file(root.join("data/manager_settings.json")).unwrap();
        std::fs::write(root.join("data/app.sqlite3"), "fixture").unwrap();
        assert!(runtime_configuration_present(&root));
        std::fs::remove_file(root.join("proxies/proxy_pool.json")).unwrap();
        assert!(runtime_configuration_present(&root));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn ubuntu_based_systems_are_supported() {
        assert!(debian_family("ID=ubuntu\nVERSION_ID=\"24.04\""));
        assert!(debian_family("ID=linuxmint\nID_LIKE=\"ubuntu debian\""));
        assert!(debian_family("ID=pop\nID_LIKE=\"ubuntu debian\""));
        assert!(!debian_family("ID=fedora\nID_LIKE=\"rhel centos\""));
        assert!(!debian_family("VERSION_ID=ubuntu"));
    }

    #[test]
    fn local_service_discovery_accepts_desktop_and_standalone_tokens() {
        assert!(valid_local_session_token(&"a".repeat(32)));
        assert!(valid_local_session_token(&"b".repeat(64)));
        assert!(!valid_local_session_token(&"a".repeat(16)));
        assert!(!valid_local_session_token(&"z".repeat(32)));
        assert!(!valid_local_session_token(&format!("{}\r\n", "a".repeat(30))));
    }

    #[test]
    fn runtime_install_refuses_running_and_cleanup_tasks() {
        assert!(tasks_block_runtime_install(&serde_json::json!({"p": {"status": "running"}})).unwrap());
        assert!(tasks_block_runtime_install(&serde_json::json!({"p": {"status": "failed", "lifecycle_active": true}})).unwrap());
        assert!(!tasks_block_runtime_install(&serde_json::json!({"p": {"status": "published", "lifecycle_active": false}})).unwrap());
        assert!(tasks_block_runtime_install(&serde_json::json!([])).is_err());
    }

    #[test]
    fn copied_code_does_not_claim_dependency_setup_completed() {
        let root = std::env::temp_dir().join(format!("runtime-marker-{}", Uuid::new_v4().simple()));
        std::fs::create_dir_all(root.join("data")).unwrap();
        std::fs::write(root.join("VERSION"), "1.1.0\n").unwrap();
        assert!(!runtime_version_current(&root));
        std::fs::write(root.join("data/runtime-installed-version"), "1.0.19\n").unwrap();
        assert!(!runtime_version_current(&root));
        std::fs::write(root.join("data/runtime-installed-version"), "1.1.0\n").unwrap();
        assert!(runtime_version_current(&root));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn code_only_update_keeps_installed_dependencies() {
        let root = std::env::temp_dir().join(format!("runtime-deps-{}", Uuid::new_v4().simple()));
        std::fs::create_dir_all(root.join("data")).unwrap();
        std::fs::write(root.join("VERSION"), "4.5.3\n").unwrap();
        std::fs::write(root.join("RUNTIME_DEPENDENCIES"), "sha256:aa\n").unwrap();
        // Setup for an older release without a dependency marker still needs one run.
        std::fs::write(root.join("data/runtime-installed-version"), "4.5.2\n").unwrap();
        assert!(!runtime_version_current(&root));
        std::fs::write(root.join("data/runtime-installed-dependencies"), "sha256:aa\n").unwrap();
        assert!(runtime_version_current(&root));
        std::fs::write(root.join("data/runtime-installed-dependencies"), "sha256:bb\n").unwrap();
        assert!(!runtime_version_current(&root));
        // An environment rebuild that did not finish removes the version marker.
        std::fs::write(root.join("data/runtime-installed-dependencies"), "sha256:aa\n").unwrap();
        std::fs::remove_file(root.join("data/runtime-installed-version")).unwrap();
        assert!(!runtime_version_current(&root));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn runtime_update_keeps_brain_activation_and_user_data() {
        let root = std::env::temp_dir().join(format!("runtime-update-{}", Uuid::new_v4().simple()));
        let source = root.join("payload");
        let destination = root.join("runtime");
        std::fs::create_dir_all(source.join("automation/brains/facebook_live/bundled_default")).unwrap();
        std::fs::create_dir_all(destination.join("automation/brains/facebook_reel/1.2.3")).unwrap();
        std::fs::create_dir_all(destination.join("profiles/p/chrome_data")).unwrap();
        std::fs::write(source.join("automation/brains/catalog.json"), "bundled catalog").unwrap();
        std::fs::write(source.join("automation/brains/facebook_live/bundled_default/manifest.json"), "new live").unwrap();
        std::fs::write(destination.join("automation/brains/catalog.json"), "user activation").unwrap();
        std::fs::write(destination.join("automation/brains/facebook_reel/1.2.3/manifest.json"), "custom").unwrap();
        std::fs::write(destination.join("profiles/p/chrome_data/session"), "session").unwrap();
        copy_setup_payload(&source, &destination).unwrap();
        assert_eq!(std::fs::read_to_string(destination.join("automation/brains/catalog.json")).unwrap(), "user activation");
        assert_eq!(std::fs::read_to_string(destination.join("profiles/p/chrome_data/session")).unwrap(), "session");
        assert_eq!(std::fs::read_to_string(destination.join("automation/brains/facebook_reel/1.2.3/manifest.json")).unwrap(), "custom");
        assert_eq!(std::fs::read_to_string(destination.join("automation/brains/facebook_live/bundled_default/manifest.json")).unwrap(), "new live");
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn legacy_profile_migration_is_complete_and_idempotent() {
        let test_root =
            std::env::temp_dir().join(format!("automat-fb-migration-{}", Uuid::new_v4().simple()));
        let source = test_root.join("legacy");
        let destination = test_root.join("runtime");
        std::fs::create_dir_all(source.join("profiles/profile_002/chrome_data")).unwrap();
        std::fs::create_dir_all(source.join("profiles/shared_media")).unwrap();
        std::fs::create_dir_all(source.join("data")).unwrap();
        std::fs::create_dir_all(source.join("proxies")).unwrap();
        std::fs::create_dir_all(source.join("automation/brains")).unwrap();
        std::fs::write(
            source.join("profiles/profile_002/config.json"),
            "profile-v1",
        )
        .unwrap();
        std::fs::write(
            source.join("profiles/profile_002/chrome_data/Preferences"),
            "session",
        )
        .unwrap();
        std::fs::write(source.join("profiles/shared_media/video.mp4"), "media").unwrap();
        std::fs::write(source.join("data/posting_queue.json"), "queue").unwrap();
        std::fs::write(source.join("data/manager_settings.json"), "settings").unwrap();
        std::fs::write(source.join("proxies/proxy_pool.json"), "proxies").unwrap();
        std::fs::write(source.join("automation/brains/catalog.json"), "brains").unwrap();

        assert!(migrate_legacy_user_data(&source, &destination).unwrap());
        assert_eq!(
            std::fs::read_to_string(destination.join("profiles/profile_002/config.json")).unwrap(),
            "profile-v1"
        );
        assert!(destination
            .join("profiles/profile_002/chrome_data/Preferences")
            .is_file());
        assert!(destination
            .join("profiles/shared_media/video.mp4")
            .is_file());
        assert_eq!(
            std::fs::read_to_string(destination.join("data/posting_queue.json")).unwrap(),
            "queue"
        );
        assert!(destination
            .join("data/legacy_profile_migration_v1")
            .is_file());
        assert!(!destination
            .join("data/legacy_profile_migration_v1.in_progress")
            .exists());

        std::fs::write(
            source.join("profiles/profile_002/config.json"),
            "profile-v2",
        )
        .unwrap();
        assert!(!migrate_legacy_user_data(&source, &destination).unwrap());
        assert_eq!(
            std::fs::read_to_string(destination.join("profiles/profile_002/config.json")).unwrap(),
            "profile-v1"
        );

        let resumed = test_root.join("resumed-runtime");
        std::fs::create_dir_all(resumed.join("profiles/profile_002")).unwrap();
        std::fs::create_dir_all(resumed.join("data")).unwrap();
        std::fs::write(
            resumed.join("profiles/profile_002/config.json"),
            "partial-profile",
        )
        .unwrap();
        std::fs::write(
            resumed.join("data/legacy_profile_migration_v1.in_progress"),
            source.display().to_string(),
        )
        .unwrap();
        assert!(migrate_legacy_user_data(&source, &resumed).unwrap());
        assert_eq!(
            std::fs::read_to_string(resumed.join("profiles/profile_002/config.json")).unwrap(),
            "profile-v2"
        );
        assert!(!resumed
            .join("data/legacy_profile_migration_v1.in_progress")
            .exists());

        std::fs::remove_dir_all(test_root).unwrap();
    }
}
