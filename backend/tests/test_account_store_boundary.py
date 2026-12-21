import ast
import asyncio
import json
import os
from pathlib import Path
import shutil

import pytest

from backend import run_context
from backend.stores import accounts


def test_profile_config_path_is_owned_by_store():
    root = Path(__file__).resolve().parents[2]
    allowed = {"backend/stores/accounts.py", "backend/db/importer.py", "backend/services/profile_transfer.py"}
    direct_access = []
    for package in ("backend", "automation"):
        for file in (root / package).rglob("*.py"):
            relative = file.relative_to(root)
            if "tests" in relative.parts or "venv" in relative.parts or relative.as_posix() in allowed:
                continue
            if any(isinstance(node, ast.Constant) and node.value in ("config.json", "*/config.json")
                   for node in ast.walk(ast.parse(file.read_bytes()))):
                direct_access.append(relative.as_posix())
    assert not direct_access
    assert "config.json" not in (root / "scripts/run_profile.sh").read_text(encoding="utf-8")
    native = (root / "manager-app/src-tauri/src/main.rs").read_text(encoding="utf-8")
    before, offline = native.split("fn root_has_profiles", 1)
    _, after = offline.split("fn copy_user_data_tree", 1)
    assert '.join("config.json")' not in before + after


def test_run_contexts_carry_only_children_settings(tmp_path):
    accounts.write(tmp_path, {
        "name": "Account", "behavior_seed": 23, "browser_zoom": 90,
        "account": {"email": "private", "password": "private"},
        "fingerprint": {"language": "en-US", "unrelated": "private"},
        "automation": {"reel_template": "t2", "unrelated": "private"},
        "network": {"proxy_host": "local-proxy", "proxy_pass": "proxy-only"},
    })
    with run_context.runner_input(tmp_path) as child:
        assert json.load(child) == {"name": "Account", "behavior_seed": 23, "browser_zoom": 90,
                                    "fingerprint": {"language": "en-US"}, "automation": {"reel_template": "t2"}}
    launcher = run_context.launcher_settings(tmp_path)
    assert launcher == {"fingerprint": {"language": "en-US"},
                        "network": {"proxy_host": "local-proxy", "proxy_pass": "proxy-only"}}


@pytest.mark.skipif(not shutil.which("jq"), reason="launcher requires jq")
def test_launcher_reads_stdin_and_backend_applies_reported_status(tmp_path, monkeypatch):
    from backend.services import docker_service

    profile = tmp_path / "profiles/profile_001"
    profile.mkdir(parents=True)
    accounts.write(profile, {"name": "fixture", "status": "stopped", "container": {"ws_port": 6123}})
    fake_docker = tmp_path / "docker"
    fake_docker.write_text("""#!/bin/bash
case "$1" in
  ps) ;;
  run) echo fake-container ;;
  inspect) echo true ;;
  exec) exit 0 ;;
  *) exit 1 ;;
esac
""")
    fake_docker.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(docker_service, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(docker_service, "PROFILES_DIR", profile.parent)
    result = asyncio.run(docker_service.run_profile_launcher(profile.name, "start", timeout=5))
    assert result.returncode == 0
    assert "127.0.0.1:6123" in result.stdout
    assert "PROFILE_LAUNCH_STATUS" not in result.stdout
    assert accounts.read(profile)["status"] == "running"
