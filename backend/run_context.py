"""Pass only the profile settings needed by a child process."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryFile

from backend.stores import accounts


def runner_settings(profile_dir):
    try:
        profile = accounts.read(profile_dir)
    except (OSError, ValueError):
        return {}
    fingerprint = section(profile, "fingerprint")
    automation = section(profile, "automation")
    return {
        **{key: profile[key] for key in ("name", "browser_zoom", "behavior_mode", "behavior_seed") if key in profile},
        "fingerprint": {key: fingerprint[key] for key in ("screen_resolution", "language") if key in fingerprint},
        "automation": {key: automation[key] for key in ("reel_template",) if key in automation},
    }


@contextmanager
def runner_input(profile_dir):
    with encode_input(runner_settings(profile_dir)) as stream:
        yield stream


def section(profile, key):
    value = profile.get(key)
    return value if isinstance(value, dict) else {}


def launcher_settings(profile_dir):
    profile = accounts.read(profile_dir)
    fields = {
        "container": ("vnc_port", "ws_port"),
        "requested_environment": ("screen_resolution", "timezone", "language", "rendering_mode"),
        "fingerprint": ("screen_resolution", "color_depth", "timezone", "language"),
        "resources": ("cpu_limit", "memory_mb"),
        "network": ("proxy_host", "proxy_port", "proxy_user", "proxy_pass"),
    }
    return {name: {key: value[key] for key in keys if key in value}
            for name, keys in fields.items() if (value := section(profile, name))}


@contextmanager
def encode_input(value):
    with TemporaryFile() as stream:
        stream.write(json.dumps(value).encode())
        stream.seek(0)
        yield stream


if __name__ == "__main__":
    # Standalone launchers capture this JSON directly in the shell.
    print(json.dumps(launcher_settings(Path(sys.argv[1]))))
