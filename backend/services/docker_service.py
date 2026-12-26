import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
import psutil
from backend.config import (
    ROOT_DIR,
    PROFILES_DIR,
    SCRIPTS_DIR,
    OCR_RUNTIME,
    CPU_THREADS,
    TOTAL_MEMORY_GB,
)
from backend.services.resource_service import (
    settings_manager,
    cpu_job_cap,
    recommended_ocr_threads,
    resource_admission_decision,
)
from backend.run_context import encode_input, launcher_settings
from backend.services.profile_service import creation_lock, environment_differences, utc_now
from backend.services.android_devices import ensure_not_android
from backend.stores import accounts as account_store

container_stats_cache: dict[str, dict] = {}
profile_disk_usage_cache: dict[str, str] = {}

recent_cpu_samples: list[float] = []
current_cpu_percent: float = 0.0
current_gpu_percent: float = 0.0
current_gpu_memory_percent: float | None = None
gpu_model: str = "Integrated / Software"

# Detect GPU model on init
try:
    lspci = subprocess.check_output(
        "lspci | grep -iE 'vga|3d|display'",
        shell=True,
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=2,
    ).strip()
    if lspci:
        raw = lspci.split(":")[-1].strip()
        raw = re.sub(r"Corporation\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"[\[\]]", "", raw)
        raw = re.sub(r"\(rev \d+\)", "", raw, flags=re.IGNORECASE).strip()
        if raw:
            gpu_model = raw
except Exception:
    pass

_prev_gpu_rc6 = None
_prev_gpu_time = None
_prev_gpu_freq = None


def intel_gpu_load_percent(
    elapsed_ms: float,
    rc6_ms: float,
    freq_mhz: float | None,
    max_freq_mhz: float | None,
) -> float:
    """Estimate Intel iGPU load from RC6 residency and clock speed.

    Time outside RC6 only says the GPU was awake: a browser that wakes it for
    every frame keeps it out of RC6 while it idles at its lowest clock. Scale
    the awake share by the clock against its maximum so light, frequent work
    reads as light.
    """
    if elapsed_ms <= 0:
        return 0.0
    awake = min(1.0, max(0.0, (elapsed_ms - rc6_ms) / elapsed_ms))
    if freq_mhz and max_freq_mhz and max_freq_mhz > 0:
        awake *= min(1.0, max(0.0, freq_mhz / max_freq_mhz))
    return float(round(awake * 100))


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None

def sample_cpu():
    global current_cpu_percent, recent_cpu_samples
    try:
        current_cpu_percent = psutil.cpu_percent(interval=None)
        recent_cpu_samples.append(current_cpu_percent)
        if len(recent_cpu_samples) > 15:
            recent_cpu_samples.pop(0)
    except Exception:
        pass

def get_current_cpu_percent() -> float:
    global current_cpu_percent
    if current_cpu_percent == 0.0:
        val = psutil.cpu_percent(interval=None)
        if val > 0.0:
            current_cpu_percent = val
    return current_cpu_percent

def get_current_gpu_percent() -> float:
    return current_gpu_percent

def get_gpu_model() -> str:
    return gpu_model

def sustained_cpu_percent() -> float:
    if not recent_cpu_samples:
        return current_cpu_percent
    return sum(recent_cpu_samples) / len(recent_cpu_samples)

def sample_gpu():
    global current_gpu_percent, current_gpu_memory_percent, gpu_model, _prev_gpu_rc6, _prev_gpu_time, _prev_gpu_freq
    # 1. Check NVIDIA
    try:
        nv = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=0.3,
        ).strip()
        if nv:
            parts = [s.strip() for s in nv.split(",")]
            gpu_model = parts[0] or "NVIDIA GPU"
            current_gpu_percent = float(parts[1]) if len(parts) > 1 else 0.0
            if len(parts) > 3 and float(parts[3]) > 0:
                current_gpu_memory_percent = round(float(parts[2]) / float(parts[3]) * 100, 1)
            return
    except Exception:
        pass

    # 2. Check Intel DRM sysfs RC6 residency
    try:
        rc6_paths = [
            Path("/sys/class/drm/card1/gt/gt0/rc6_residency_ms"),
            Path("/sys/class/drm/card0/gt/gt0/rc6_residency_ms"),
        ]
        rc6_path = next((p for p in rc6_paths if p.exists()), None)
        if rc6_path:
            card = rc6_path.parents[2]
            now = time.time() * 1000
            rc6 = int(rc6_path.read_text(encoding="utf-8").strip())
            freq = _read_int(card / "gt_cur_freq_mhz")
            max_freq = _read_int(card / "gt_RP0_freq_mhz") or _read_int(card / "gt_max_freq_mhz")
            if _prev_gpu_time and _prev_gpu_rc6 is not None:
                # Average the clock at both ends of the interval.
                freqs = [f for f in (_prev_gpu_freq, freq) if f]
                avg_freq = sum(freqs) / len(freqs) if freqs else None
                current_gpu_percent = intel_gpu_load_percent(
                    now - _prev_gpu_time, rc6 - _prev_gpu_rc6, avg_freq, max_freq
                )
            _prev_gpu_rc6 = rc6
            _prev_gpu_time = now
            _prev_gpu_freq = freq
    except Exception:
        pass

def sample_container_stats():
    global container_stats_cache
    try:
        out = subprocess.check_output(
            ["docker", "stats", "--no-stream", '--format={{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        stats_map = {}
        if out:
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    name = parts[0].strip()
                    cpu_str = parts[1].strip() or "0.0%"
                    mem_str = parts[2].strip() or "0B"
                    if cpu_str.endswith("%"):
                        try:
                            raw = float(cpu_str.replace("%", "").strip())
                            cpu_str = f"{raw:.1f}%"
                        except ValueError:
                            pass
                    stats_map[name] = {"cpu": cpu_str, "mem": mem_str}
        container_stats_cache.clear()
        container_stats_cache.update(stats_map)
    except Exception:
        pass

def get_container_stats(container_name: str) -> dict:
    return container_stats_cache.get(container_name, {})

def get_all_container_stats() -> dict:
    return dict(container_stats_cache)

def sample_profile_disk_usage():
    global profile_disk_usage_cache
    try:
        if not PROFILES_DIR.exists():
            return
        for entry in PROFILES_DIR.iterdir():
            if entry.is_dir() and account_store.exists(entry):
                profile_id = entry.name
                usage = get_profile_disk_usage(profile_id)
                if usage:
                    profile_disk_usage_cache[profile_id] = usage
    except Exception:
        pass

def get_profile_disk_usage(profile_id: str) -> str | None:
    if profile_id in profile_disk_usage_cache:
        return profile_disk_usage_cache[profile_id]
    profile_path = PROFILES_DIR / profile_id
    if not profile_path.exists():
        return None
    try:
        out = subprocess.check_output(
            ["du", "-sk", str(profile_path)],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        match = re.match(r"^(\d+)", out)
        if match:
            kb = int(match.group(1))
            if kb >= 1024 * 1024:
                formatted = f"{kb / (1024 * 1024):.1f} GiB"
            elif kb >= 1024:
                formatted = f"{kb / 1024:.1f} MiB"
            else:
                formatted = f"{kb} KiB"
            profile_disk_usage_cache[profile_id] = formatted
            return formatted
    except Exception:
        pass
    return None

def get_container_status(profile_id: str, *, strict: bool = False) -> str:
    container_name = f"isolated_{profile_id}"
    try:
        output = subprocess.check_output(
            ["docker", "ps", "-a", "--filter", f"name=^/{container_name}$", '--format={{.Status}}'],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        if not output:
            return "stopped"
        if "Paused" in output:
            return "paused"
        if "Up" in output:
            return "running"
        return "stopped"
    except Exception:
        if strict:
            raise
        return "stopped"

# The account list is polled by several windows at once; they share one docker call and reuse its
# answer this long. Any container start, stop or removal through this module clears it at once.
CONTAINER_STATUS_TTL_S = 2.0
_status_flight = threading.Lock()
_status_cache: tuple[float, int, dict] | None = None
_status_generation = 0


def invalidate_container_statuses() -> None:
    global _status_cache, _status_generation
    _status_generation += 1
    _status_cache = None


def get_container_statuses(max_age: float = CONTAINER_STATUS_TTL_S) -> dict | None:
    """Status of every profile container from one docker call; None if docker failed.

    Use this instead of get_container_status in a loop: while containers start,
    each docker call can take seconds. Concurrent callers wait for the same call; an answer
    younger than `max_age` seconds is reused (0 always asks docker).
    """
    global _status_cache
    with _status_flight:
        cached = _status_cache
        if cached is not None and cached[1] == _status_generation and time.monotonic() - cached[0] < max_age:
            return dict(cached[2])
        generation = _status_generation
        statuses = _read_container_statuses()
        if statuses is not None and generation == _status_generation:
            _status_cache = (time.monotonic(), generation, statuses)
        return None if statuses is None else dict(statuses)


def _read_container_statuses() -> dict | None:
    try:
        output = subprocess.check_output(
            ["docker", "ps", "-a", "--filter", "name=^/isolated_", "--format={{.Names}}\t{{.Status}}"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        return None
    statuses = {}
    for line in output.splitlines():
        name, _, status = line.strip().partition("\t")
        if not name.startswith("isolated_"):
            continue
        statuses[name.removeprefix("isolated_")] = (
            "paused" if "Paused" in status else "running" if "Up" in status else "stopped")
    return statuses

def count_running_profile_containers() -> int:
    try:
        output = subprocess.check_output(
            ["docker", "ps", "--filter", "name=^/isolated_", '--format={{.Names}}'],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        return len([line for line in output.splitlines() if line.strip()]) if output else 0
    except Exception:
        return 0

memory_admission_paused = False
last_queue_container_start_at = 0.0
CONTAINER_START_SPACING_MS = 10000
container_admission_lock = threading.Lock()

def get_scheduler_config() -> dict:
    mode_snapshot = settings_manager.get_snapshot()
    limits = mode_snapshot["limits"]
    if settings_manager.resource_mode in ('auto', 'extreme', 'custom'):
        from backend.services import adaptive_runtime
        decision = adaptive_runtime.current_decision()
        limits = {
            "max_publishers": decision.max_publishers,
            "max_preparers": decision.max_preparers,
            "max_total_automation_tasks": decision.limit,
            "max_active_profile_containers": decision.max_containers,
        }
        if settings_manager.resource_mode == 'custom':
            custom = settings_manager.custom_limits
            limits.update(max_publishers=decision.limit,
                          max_post_publishers=min(decision.limit, custom['max_posts']),
                          max_live_publishers=min(decision.limit, custom['max_live']))
        else:
            limits.update(max_post_publishers=decision.max_publishers,
                          max_live_publishers=decision.max_publishers)
    # PC and phone jobs together never pass the CPU cap; no PC limit may exceed it either.
    cpu_cap = cpu_job_cap(CPU_THREADS)
    return {
        "max_publishers": min(cpu_cap, limits["max_publishers"]),
        "max_post_publishers": min(cpu_cap, limits.get('max_post_publishers', limits['max_publishers'])),
        "max_live_publishers": min(cpu_cap, limits.get('max_live_publishers', limits['max_publishers'])),
        "max_preparers": min(cpu_cap, limits["max_preparers"]),
        "max_total_automation_tasks": min(cpu_cap, limits["max_total_automation_tasks"]),
        "max_active_profile_containers": limits["max_active_profile_containers"],
        "max_cpu_jobs": cpu_cap,
        "lease_ttl_ms": 60000,
        "heartbeat_interval_ms": 15000,
    }

def resource_mode_snapshot() -> dict:
    global memory_admission_paused
    vmem = psutil.virtual_memory()
    total_mem = vmem.total
    used_mem = vmem.used
    mem_used_pct = (used_mem / total_mem) * 100 if total_mem > 0 else 0.0
    cpu_pct = sustained_cpu_percent()

    from backend.services import adaptive_runtime
    if adaptive_runtime.adaptive_enabled():
        admission = adaptive_runtime.admission()
    else:
        admission = resource_admission_decision(
            memory_used_percent=mem_used_pct,
            cpu_percent=cpu_pct,
            paused_for_memory=memory_admission_paused,
            milliseconds_since_last_start=(time.time() * 1000) - last_queue_container_start_at,
            start_spacing_ms=CONTAINER_START_SPACING_MS,
        )
    memory_admission_paused = admission.get("memoryPaused", False)

    scheduler_cfg = get_scheduler_config()
    cpu_model_str = psutil.cpu_freq() # fallback string if model not easily in psutil
    try:
        with open("/proc/cpuinfo", "r") as f:
            for line in f:
                if "model name" in line:
                    cpu_model_str = line.split(":", 1)[1].strip()
                    break
    except Exception:
        cpu_model_str = "x86_64 CPU"

    return {
        "ocr_engine": settings_manager.ocr_selection(),
        "selected_mode": settings_manager.resource_mode,
        "effective_mode": settings_manager.resource_mode,
        "recommended_mode": 'auto',
        "limits": {
            **scheduler_cfg,
            "ocr_threads_per_worker": recommended_ocr_threads(CPU_THREADS, scheduler_cfg["max_cpu_jobs"]),
        },
        "hardware": {
            "total_memory_gb": round(TOTAL_MEMORY_GB, 1),
            "cpu_threads": CPU_THREADS,
            "cpu_model": cpu_model_str,
            "ocr": OCR_RUNTIME,
        },
        "supported_modes": {
            'auto': True, 'extreme': True, 'custom': True,
        },
        "runtime": {
            "memory_used_percent": round(mem_used_pct, 1),
            "sustained_cpu_percent": round(cpu_pct, 1),
            "active_profile_containers": count_running_profile_containers(),
            "admission_allowed": admission["allowed"],
            "admission_reason": admission["reason"],
            "memory_paused": memory_admission_paused,
        },
        "adaptive": adaptive_runtime.snapshot(),
    }

def claim_container_start_admission() -> dict:
    # API requests may arrive on different threads; checking spacing and
    # reserving the next start must be one operation.
    with container_admission_lock:
        return _claim_container_start_admission()


def _claim_container_start_admission() -> dict:
    global last_queue_container_start_at
    from backend.services.storage_housekeeping import disk_too_low
    # A publish that runs out of disk midway can leave its outcome unknown.
    if disk_too_low():
        return {"allowed": False, "reason": "low_disk_space"}
    snapshot = resource_mode_snapshot()
    if snapshot['runtime']['active_profile_containers'] >= snapshot['limits']['max_active_profile_containers']:
        return {'allowed': False, 'reason': 'container_capacity_reached'}
    if snapshot["runtime"]["admission_allowed"]:
        last_queue_container_start_at = time.time() * 1000
        return {"allowed": True, "reason": "admission_granted"}
    return {"allowed": False, "reason": snapshot["runtime"]["admission_reason"]}

# Niceness of automation workers: they still use every idle CPU but yield it to the backend.
AUTOMATION_WORKER_NICE = 10


def automation_worker_env() -> dict:
    scheduler_cfg = get_scheduler_config()
    # Phone jobs take no PC slot, so up to the CPU cap of jobs may each load an OCR model.
    threads = recommended_ocr_threads(CPU_THREADS, scheduler_cfg["max_cpu_jobs"])
    env = os.environ.copy()
    # Cloud service credentials are not needed by browser automation subprocesses.
    env.pop("WORKER_CREDENTIAL", None)
    env["AUTOMAT_FB_ROOT"] = str(ROOT_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    env["AUTOMATION_OCR_ENGINE"] = OCR_RUNTIME["engine"]
    env["AUTOMATION_OCR_THREADS"] = str(threads)
    env["AUTOMATION_OCR_DEVICE"] = OCR_RUNTIME["device"]
    # Workers run below the backend's priority (automation/engine/process_priority.py): with many
    # jobs at once their OCR took every CPU, and the backend could not answer the app's pages.
    env["AUTOMATION_WORKER_NICE"] = str(AUTOMATION_WORKER_NICE)
    return env


def sanitize_profile_action_error(profile_id: str, message: str) -> str:
    """Keep actionable launch diagnostics while removing stored proxy secrets."""
    sanitized = re.sub(
        r"(?i)(socks5h?://)[^@\s]+@",
        r"\1[REDACTED]@",
        str(message or ""),
    )
    profile_dir = PROFILES_DIR / profile_id
    try:
        profile = account_store.read(profile_dir)
        network = profile.get("network") or {}
        for key in ("proxy_user", "proxy_pass"):
            secret = str(network.get(key) or "")
            if secret:
                sanitized = sanitized.replace(secret, "[REDACTED]")
    except Exception:
        pass
    sanitized = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", sanitized)
    sanitized = "\n".join(line.rstrip() for line in sanitized.splitlines()).strip()
    return sanitized[-12000:] or "The profile action failed without diagnostic output."

async def run_profile_action(profile_id: str, action: str) -> dict:
    if action not in ("start", "stop", "pause", "unpause"):
        raise ValueError("Invalid action")
    ensure_not_android(profile_id, "Starting or stopping a browser")
    if action == "start":
        from backend.services.storage_housekeeping import wait_for_cache_trim
        await wait_for_cache_trim(profile_id)
    original_status = get_container_status(profile_id)
    proc = await run_profile_launcher(profile_id, action, timeout=30)
    if proc.returncode != 0:
        raw_error = proc.stderr.strip() or f"Failed to run {action} on {profile_id}"
        raise RuntimeError(sanitize_profile_action_error(profile_id, raw_error))
    if action == "start" and original_status != "running":
        record_effective_profile_environment(profile_id)
    if action == "stop" and original_status != "stopped":
        from backend.services.account_activity import note_active
        note_active(profile_id)
    return {"success": True, "message": proc.stdout.strip()}


async def run_profile_launcher(profile_id: str, action: str, *, timeout: float):
    profile_dir = PROFILES_DIR / profile_id
    script = Path(__file__).resolve().parents[2] / "scripts/run_profile.sh"
    if not script.is_file():
        script = SCRIPTS_DIR / "run_profile.sh"
    payload = launcher_settings(profile_dir) if action == "start" else {}
    env = {**os.environ, "AUTOMAT_FB_ROOT": str(ROOT_DIR)}
    invalidate_container_statuses()
    try:
        with encode_input(payload) as context:
            result = await asyncio_subprocess_run(["bash", str(script), profile_id, action, "--context-stdin"],
                                                cwd=str(ROOT_DIR), timeout=timeout, stdin=context, env=env)
    finally:
        invalidate_container_statuses()
    output = []
    for line in result.stdout.splitlines():
        prefix, sep, status = line.partition("=")
        if sep and prefix == "PROFILE_LAUNCH_STATUS" and status in ("running", "stopped", "paused"):
            with creation_lock():
                try:
                    profile = account_store.read(profile_dir)
                except FileNotFoundError:
                    continue
                if profile.get("status") != status:
                    profile["status"] = status
                    account_store.write(profile_dir, profile)
        else:
            output.append(line)
    return SubprocessResult(result.returncode, "\n".join(output), result.stderr)


def _container_text(container_name: str, command: str) -> str | None:
    try:
        result = subprocess.run(
            ["docker", "exec", container_name, "sh", "-lc", command],
            capture_output=True, text=True, timeout=5, check=False,
        )
        value = result.stdout.strip()
        return value or None
    except Exception:
        return None


def _parse_json_object(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _renderer_is_software(renderer: str | None) -> bool:
    return bool(renderer and re.search(
        r"llvmpipe|softpipe|swiftshader|software rasterizer",
        renderer,
        flags=re.IGNORECASE,
    ))


def _browser_observation_values(browser: dict | None) -> dict:
    """Normalize values measured by the localhost page running in Chrome."""
    browser = browser or {}
    screen = browser.get("screen") if isinstance(browser.get("screen"), dict) else {}
    webgl = browser.get("webgl") if isinstance(browser.get("webgl"), dict) else {}
    renderer = webgl.get("unmasked_renderer") or webgl.get("renderer")
    vendor = webgl.get("unmasked_vendor") or webgl.get("vendor")
    screen_resolution = None
    if screen.get("width") and screen.get("height"):
        screen_resolution = f"{screen['width']}x{screen['height']}"
    return {
        "screen_resolution": screen_resolution,
        "timezone": browser.get("timezone"),
        "language": browser.get("language"),
        "languages": browser.get("languages"),
        "user_agent": browser.get("user_agent"),
        "platform": browser.get("platform"),
        "hardware_concurrency": browser.get("hardware_concurrency"),
        "device_memory": browser.get("device_memory"),
        "webdriver": browser.get("webdriver"),
        "webgl_vendor": vendor,
        "webgl_renderer": renderer,
        "screen": screen or None,
        "user_agent_data": browser.get("user_agent_data"),
    }


def observe_container_environment(profile_id: str) -> dict:
    """Collect container values and the browser's localhost self-observation."""
    container_name = f"isolated_{profile_id}"
    geometry = None
    for _ in range(20):
        geometry = _container_text(
            container_name,
            "xdotool getdisplaygeometry 2>/dev/null | tr ' ' 'x'",
        )
        if geometry:
            break
        time.sleep(0.5)
    timezone_name = _container_text(
        container_name,
        "cat /etc/timezone 2>/dev/null || readlink /etc/localtime | sed 's#^.*/zoneinfo/##'",
    )
    system_locale = _container_text(container_name, "printf '%s' \"${LANG:-}\"")
    browser_version = _container_text(container_name, "google-chrome --version 2>/dev/null")
    rendering_status = _parse_json_object(_container_text(
        container_name,
        "cat /run/rendering-status.json 2>/dev/null",
    ))
    browser_probe = None
    for _ in range(20):
        browser_probe = _parse_json_object(_container_text(
            container_name,
            "cat /run/browser-observation.json 2>/dev/null",
        ))
        if browser_probe:
            break
        time.sleep(0.25)
    browser_values = _browser_observation_values(browser_probe)
    display_renderer = (
        rendering_status.get("renderer") if rendering_status else None
    ) or _container_text(
        container_name,
        "glxinfo -B 2>/dev/null | sed -n 's/^OpenGL renderer string: //p' | head -1",
    )
    browser_renderer = browser_values.get("webgl_renderer")
    if rendering_status is not None:
        rendering_status = {
            **rendering_status,
            "display_renderer": display_renderer,
            "browser_webgl_vendor": browser_values.get("webgl_vendor"),
            "browser_webgl_renderer": browser_renderer,
            "accelerated": (
                not _renderer_is_software(browser_renderer)
                if browser_renderer
                else bool(rendering_status.get("accelerated"))
            ),
        }
        if browser_renderer and _renderer_is_software(browser_renderer):
            rendering_status["effective_mode"] = "software"
            rendering_status["fallback_reason"] = "Chrome WebGL reports software rendering"
        elif browser_renderer and rendering_status.get("requested_mode") == "host_gpu":
            rendering_status["effective_mode"] = "host_gpu"
            rendering_status["fallback_reason"] = ""
    return {
        "source": "browser_probe" if browser_probe else "container_runtime",
        "observed_at": utc_now(),
        "screen_resolution": browser_values.get("screen_resolution") or geometry,
        "timezone": browser_values.get("timezone") or timezone_name,
        "language": browser_values.get("language"),
        "languages": browser_values.get("languages"),
        "system_locale": system_locale,
        "browser_version": browser_version,
        "webgl_vendor": browser_values.get("webgl_vendor"),
        "webgl_renderer": browser_renderer or display_renderer,
        "rendering": rendering_status,
        "user_agent": browser_values.get("user_agent"),
        "platform": browser_values.get("platform"),
        "hardware_concurrency": browser_values.get("hardware_concurrency"),
        "device_memory": browser_values.get("device_memory"),
        "webdriver": browser_values.get("webdriver"),
        "screen": browser_values.get("screen"),
        "user_agent_data": browser_values.get("user_agent_data"),
        "note": (
            "Browser-visible values were measured by a localhost page without CDP."
            if browser_probe else
            "The browser probe did not complete; values are limited to the container runtime."
        ),
    }


def record_effective_profile_environment(profile_id: str) -> None:
    profile_dir = PROFILES_DIR / profile_id
    try:
        profile = account_store.read(profile_dir)
        requested = profile.get("requested_environment") or {}
        network = profile.get("network") or {}
        container_id = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", f"isolated_{profile_id}"],
            text=True, stderr=subprocess.DEVNULL, timeout=3,
        ).strip()
        limits_raw = subprocess.check_output(
            [
                "docker", "inspect", "-f",
                "{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}",
                f"isolated_{profile_id}",
            ],
            text=True, stderr=subprocess.DEVNULL, timeout=3,
        ).strip().split()
        nano_cpus = int(limits_raw[0]) if limits_raw else 0
        memory_bytes = int(limits_raw[1]) if len(limits_raw) > 1 else 0
        profile["effective_environment"] = {
            **requested,
            "network_mode": network.get("mode", "direct"),
            "proxy_endpoint": (
                f"{network.get('proxy_host')}:{network.get('proxy_port')}"
                if network.get("proxy_host") else None
            ),
            "configuration_revision": profile.get("configuration_revision"),
            "container_id": container_id,
            "applied_at": utc_now(),
            "network_preflight": _container_text(
                f"isolated_{profile_id}",
                "cat /run/network-preflight.status 2>/dev/null",
            ),
        }
        profile["effective_resources"] = {
            "cpu_limit": nano_cpus / 1_000_000_000 if nano_cpus else None,
            "memory_mb": round(memory_bytes / (1024 * 1024)) if memory_bytes else None,
            "configuration_revision": profile.get("configuration_revision"),
            "applied_at": utc_now(),
        }
        observed = observe_container_environment(profile_id)
        observed["comparison"] = environment_differences(requested, observed)
        profile["observed_environment"] = observed
        profile["restart_required"] = False
        profile.setdefault("container", {})["id"] = container_id
        account_store.write(profile_dir, profile)
    except Exception as exc:
        print(f"Could not record effective environment for {profile_id}: {exc}")

async def paste_text_to_container(profile_id: str, text: str, mode: str = "both") -> dict:
    container_name = f"isolated_{profile_id}"
    status = get_container_status(profile_id)
    if status != "running":
        raise RuntimeError(f"Container {container_name} is not running")

    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    py_script = f"""
import base64, subprocess, sys

raw_b64 = "{b64}"
text = base64.b64decode(raw_b64).decode("utf-8")
mode = "{mode}"

try:
    p1 = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
    p1.communicate(text.encode("utf-8"))
    p2 = subprocess.Popen(["xclip", "-selection", "primary"], stdin=subprocess.PIPE)
    p2.communicate(text.encode("utf-8"))
except Exception:
    pass

if mode == "type":
    try:
        win_res = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "google-chrome"], stdout=subprocess.PIPE, text=True)
        win_ids = [w.strip() for w in win_res.stdout.split() if w.strip()]
        if win_ids:
            subprocess.run(["xdotool", "windowfocus", win_ids[-1]], check=False)
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "8", text], check=False)
    except Exception:
        pass
elif mode in ("paste", "both"):
    try:
        win_res = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "google-chrome"], stdout=subprocess.PIPE, text=True)
        win_ids = [w.strip() for w in win_res.stdout.split() if w.strip()]
        if win_ids:
            subprocess.run(["xdotool", "windowfocus", win_ids[-1]], check=False)
            subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+v"], check=False)
    except Exception:
        pass
"""
    cmd = [
        "docker", "exec", "-i", "-u", "chromeuser",
        container_name, "python3", "-c", py_script
    ]
    proc = await asyncio_subprocess_run(cmd, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Failed to paste to container")
    return {"success": True, "message": f"Text transferred to {profile_id}"}

def remove_container(profile_id: str):
    container_name = f"isolated_{profile_id}"
    try:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=10)
    except Exception:
        pass
    finally:
        invalidate_container_statuses()

class SubprocessResult:
    def __init__(self, returncode: int, stdout: str, stderr: str):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

async def asyncio_subprocess_run(cmd: list[str], cwd: str | None = None, timeout: float = 30.0,
                                *, stdin=None, env=None) -> SubprocessResult:
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdin=stdin,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return SubprocessResult(
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )
    except asyncio.TimeoutError:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise TimeoutError(f"Command {' '.join(cmd)} timed out after {timeout}s")
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
