import json
from pathlib import Path
import sqlite3

from backend.db import importer


def write_json(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_drift_report_counts_conflicts_without_disclosing_values(tmp_path, monkeypatch):
    monkeypatch.setenv("HPM_DATA_DIR", str(tmp_path / "external"))
    write_json(tmp_path, "data/android_devices.json", {"devices": {
        "USB_PRIVATE": {"aliases": ["WIFI_PRIVATE"]}, "WIFI_PRIVATE": {},
    }})
    for name, serial, user, network, detached in (
        ("private-a", "USB_PRIVATE", 10, {"proxy_id": "proxy-a", "proxy_pass": "private-proxy"}, False),
        ("private-b", "WIFI_PRIVATE", 10, {"proxy_id": "proxy-a"}, False),
        ("private-c", "UNKNOWN_PRIVATE", None, {"proxy_id": "missing"}, True),
    ):
        write_json(tmp_path, f"profiles/{name}/config.json", {
            "id": name, "account": {"facebook_uid": "private-uid"}, "network": network,
            "runtime": {"kind": "android_user", "device_serial": serial, "android_user_id": user, "detached": detached},
        })
    write_json(tmp_path, "proxies/proxy_pool.json", [{"id": "proxy-a", "host": "private-host", "profile_ids": ["private-a"]}])
    write_json(tmp_path, "data/posting_queue.json", {"daily_batches": [{"posts": [{"executions": [
        {"execution_id": "private-execution", "profile_id": "private-a"},
        {"execution_id": "private-execution", "profile_id": "missing"},
        {"profile_id": "private-b"},
    ]}]}]})
    library = tmp_path / "data/phone_manager/backups/library.sqlite3"
    library.parent.mkdir(parents=True)
    with sqlite3.connect(library) as db:
        db.executescript("""
            CREATE TABLE identities (uid TEXT PRIMARY KEY, password TEXT);
            INSERT INTO identities VALUES ('private-uid', 'private-password');
            CREATE TABLE backups (identity_uid TEXT, folder_id TEXT);
            CREATE TABLE backup_folders (id TEXT PRIMARY KEY);
            INSERT INTO backups VALUES ('unknown', 'unknown');
        """)
    db.close()

    report = importer.build_report(tmp_path, measure=False)

    expected = {"proxy_membership": 1, "proxy_details": 2, "proxy_missing": 1, "proxy_limit": 1,
                "phone_alias": 1, "phone_missing": 1, "phone_uid": 1, "phone_user": 1,
                "phone_detached": 1, "account_reference": 1, "execution_id": 2, "backup_reference": 2}
    for name, count in expected.items():
        assert f"| {importer.RULES[name]} | {count} |" in report
    assert "private-" not in report
    assert "PRIVATE" not in report


def test_benchmark_has_a_private_scratch_root_and_leaves_live_files_untouched(tmp_path, monkeypatch):
    name = "data/posting_queue.json"
    write_json(tmp_path, name, {"daily_batches": []})
    before = (tmp_path / name).read_bytes()

    def run(*args, env, **kwargs):
        scratch = Path(env["AUTOMAT_FB_ROOT"])
        assert scratch != tmp_path and scratch.stat().st_mode & 0o777 == 0o700
        assert (scratch / name).read_bytes() == before
        (scratch / name).write_bytes(b"changed")
        return importer.subprocess.CompletedProcess(args, 0, '{"queue_ms": 1, "profiles_ms": 2}\n')

    monkeypatch.setattr(importer.subprocess, "run", run)
    assert importer.benchmark(tmp_path) == {"queue_ms": 1, "profiles_ms": 2}
    assert (tmp_path / name).read_bytes() == before


def test_dry_run_writes_only_the_private_report(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOMAT_FB_ROOT", str(tmp_path))
    monkeypatch.setenv("HPM_DATA_DIR", str(tmp_path / "external"))
    monkeypatch.setattr(importer.sys, "argv", ["importer", "--dry-run"])
    monkeypatch.setattr(importer, "benchmark", lambda _: {})
    write_json(tmp_path, "data/posting_queue.json", {"daily_batches": []})
    paths = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    importer.main()

    report = tmp_path / "data/db-migration-report.md"
    assert report.stat().st_mode & 0o777 == 0o600
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p != report} == paths
