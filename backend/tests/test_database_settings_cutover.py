import json
from pathlib import Path

import pytest

from backend.db.core import Database
from backend.db.cutover import cutover_settings, export_settings
from backend.db.migrate import migrate


@pytest.fixture
def settings_runtime(tmp_path):
    database = Database(tmp_path / "app.sqlite3")
    migrate(database)
    (tmp_path / "manager_settings.json").write_text('{"resource_mode":"auto", "future_setting":true}')
    (tmp_path / "pc_identity.json").write_text('{"id":"preserved"}')
    return database


def test_import_preserves_source_and_latest_database_values(settings_runtime, tmp_path):
    cutover_settings(settings_runtime)
    with settings_runtime.transaction() as db:
        assert json.loads(db.execute("SELECT value FROM settings WHERE key='manager'").fetchone()[0])["future_setting"]
        db.execute("UPDATE settings SET value='{}' WHERE key='manager'")
        assert db.execute("SELECT state FROM storage_cutover WHERE domain='settings'").fetchone()[0] == "db"
    cutover_settings(settings_runtime)
    with settings_runtime.read() as db:
        assert db.execute("SELECT value FROM settings WHERE key='manager'").fetchone()[0] == "{}"
        assert json.loads(db.execute("SELECT value FROM settings WHERE key='pc_identity'").fetchone()[0])["id"] == "preserved"
    assert not (tmp_path / "manager_settings.json").exists()
    assert (tmp_path / "manager_settings.json.1.migrated").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "pre-db-backup-settings-1/manager_settings.json").is_file()


def test_retirement_resumes_after_partial_rename(settings_runtime, tmp_path, monkeypatch):
    original = Path.rename

    def interrupt(path, target):
        if path.name == "pc_identity.json":
            raise OSError("interrupted")
        return original(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            cutover_settings(settings_runtime)
    with settings_runtime.read() as db:
        assert db.execute("SELECT state FROM storage_cutover").fetchone()[0] == "retiring"
    assert (tmp_path / "manager_settings.json.1.migrated").is_file()
    assert (tmp_path / "pc_identity.json").is_file()
    cutover_settings(settings_runtime)
    assert (tmp_path / "pc_identity.json.1.migrated").is_file()


def test_invalid_source_keeps_legacy_authoritative(settings_runtime, tmp_path):
    malformed = tmp_path / "pc_identity.json"
    malformed.write_text("invalid JSON")
    with pytest.raises(RuntimeError, match="invalid settings"):
        cutover_settings(settings_runtime)
    assert malformed.read_text() == "invalid JSON"
    assert (tmp_path / "manager_settings.json").is_file()
    with settings_runtime.read() as db:
        assert db.execute("SELECT COUNT(*) FROM storage_cutover").fetchone()[0] == 0


def test_backend_settings_and_ocr_survive_restart_without_legacy_file(settings_runtime, tmp_path, monkeypatch):
    from backend import config
    from backend import runtime_service
    from backend.db import settings
    from backend.services import android_ownership, resource_service
    from backend.modules.phone_manager import hybrid_library

    monkeypatch.setattr(runtime_service, "DATA_DIR", tmp_path)
    monkeypatch.setattr(android_ownership, "IDENTITY_FILE", tmp_path / "pc_identity.json")
    monkeypatch.setattr(hybrid_library, "SETTINGS_FILE", tmp_path / "phone_manager.json")
    monkeypatch.setattr(config, "OCR_ENGINE_OVERRIDE", False)
    monkeypatch.setattr(resource_service, "OCR_ENGINE_OVERRIDE", False)
    monkeypatch.setattr(config, "OCR_ENGINE", "paddleocr-v5")
    monkeypatch.setattr(config, "OCR_PYTHON", config.OCR_PYTHON)
    monkeypatch.setitem(config.OCR_RUNTIME, "engine", "paddleocr-v5")
    monkeypatch.setenv("AUTOMATION_OCR_ENGINE", "paddleocr-v5")
    monkeypatch.setattr(config, "detect_ocr_runtime", lambda: {"device": "cpu", "engine": config.OCR_ENGINE})
    path = tmp_path / "manager_settings.json"
    with runtime_service.exclusive_backend() as data_dir, settings.activate(data_dir):
        manager = resource_service.ResourceSettingsManager(path)
        assert android_ownership.pc_identity()["id"] == "preserved"
        assert manager.update_ocr_engine("easyocr")["restart_required"]
        hybrid_library.set_data_dir(None)

    with runtime_service.exclusive_backend() as data_dir, settings.activate(data_dir):
        manager = resource_service.ResourceSettingsManager(path)
        config.configure_ocr_runtime(manager.ocr_engine)
        assert manager.ocr_selection()["active"] == "easyocr"
        assert not manager.ocr_selection()["restart_required"]
        assert settings.read(hybrid_library.SETTINGS_FILE) == {}
        assert settings.read(path)["future_setting"] is True
        assert android_ownership.pc_identity()["id"] == "preserved"
    assert not path.exists()
    assert not hybrid_library.SETTINGS_FILE.exists()


def test_fresh_settings_runtime_starts_without_legacy_files(tmp_path):
    from backend.db import settings

    with settings.activate(tmp_path):
        path = tmp_path / "manager_settings.json"
        assert settings.read(path) is None
        assert settings.write(path, {"resource_mode": "auto"})
        assert settings.read(path) == {"resource_mode": "auto"}
    assert not path.exists()


def test_failed_sql_write_does_not_change_resource_settings(settings_runtime, tmp_path, monkeypatch):
    from backend.db import settings
    from backend.services.resource_service import ResourceSettingsManager

    def fail(*_args):
        raise OSError("write failed")

    path = tmp_path / "manager_settings.json"
    with settings.activate(tmp_path):
        manager = ResourceSettingsManager(path)
        monkeypatch.setattr(settings, "write", fail)
        with pytest.raises(OSError, match="write failed"):
            manager.update_auto_warming(True)
        assert manager.auto_warming is False
        assert not settings.read(path).get("auto_warming")


def test_export_resumes_from_partial_swap_and_stays_legacy(settings_runtime, tmp_path, monkeypatch):
    from backend.db import settings

    cutover_settings(settings_runtime)
    with settings.activate(tmp_path):
        assert settings.write(tmp_path / "manager_settings.json", {"resource_mode": "custom"})
    replace = Path.replace

    def interrupt(path, target):
        if path.name == "pc_identity.json" and target.parent == tmp_path:
            raise OSError("interrupted during export")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted during export"):
            export_settings(settings_runtime)
    assert not (tmp_path / "pc_identity.json").exists()
    with settings.activate(tmp_path):
        assert not settings.owns(tmp_path / "manager_settings.json")
        assert settings.read(tmp_path / "manager_settings.json") == {"resource_mode": "custom"}
        assert settings.read(tmp_path / "pc_identity.json") == {"id": "preserved"}
    cutover_settings(settings_runtime)
    assert not (tmp_path / "manager_settings.json").exists()
    assert (tmp_path / "manager_settings.json.1.migrated").is_file()
    assert (tmp_path / "manager_settings.json.3.migrated").is_file()


def test_standalone_ocr_selection_reads_saved_engine_from_database(tmp_path, monkeypatch):
    from automation.engine import ocr_reader

    data = tmp_path / "data"
    data.mkdir()
    (data / "manager_settings.json").write_text('{"ocr_engine":"paddleocr-v6"}')
    database = Database(data / "app.sqlite3")
    migrate(database)
    monkeypatch.delenv("AUTOMATION_OCR_ENGINE", raising=False)
    monkeypatch.setattr(ocr_reader, "runtime_root", lambda: tmp_path)
    assert ocr_reader.selected_engine() == "paddleocr-v6"  # settings still legacy
    cutover_settings(database)
    assert not (data / "manager_settings.json").exists()
    assert ocr_reader.selected_engine() == "paddleocr-v6"
    with database.transaction() as db:
        db.execute("UPDATE settings SET value='{\"ocr_engine\":\"easyocr\"}' WHERE key='manager'")
    assert ocr_reader.selected_engine() == "easyocr"
