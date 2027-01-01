"""Shared isolation guards for backend tests.

The application lifespan intentionally leaves the process in a shutting-down
state.  TestClient lifespans, however, run inside the pytest process and must
not leak that state into the next test.
"""

import pytest

from backend.services import container_lifecycle


@pytest.fixture(autouse=True)
def isolate_backend_data_lock(tmp_path, monkeypatch):
    from backend import runtime_service
    data_dir = tmp_path / "runtime-data"
    data_dir.mkdir()
    monkeypatch.setattr(runtime_service, "DATA_DIR", data_dir)


@pytest.fixture(autouse=True)
def fresh_container_statuses():
    """The container status cache is process-wide; no test sees another test's docker answer."""
    from backend.services import docker_service
    docker_service.invalidate_container_statuses()
    yield
    docker_service.invalidate_container_statuses()


@pytest.fixture(autouse=True)
def reset_process_lifecycle_state(monkeypatch):
    """Give every test the same process-start lifecycle state."""
    monkeypatch.setattr(container_lifecycle, "SHUTTING_DOWN", False)



@pytest.fixture(autouse=True)
def isolated_phone_reservations(tmp_path):
    """Phone reservations are durable; each test gets its own empty store, never this PC's."""
    from backend.core.resources import phone_reservations
    original = phone_reservations.RESERVATIONS_FILE
    phone_reservations.reset_for_tests(tmp_path / "phone_reservations.json")
    yield
    phone_reservations.reset_for_tests(original)


@pytest.fixture(autouse=True)
def phones_not_rooted(monkeypatch):
    """The ADB root check asks the phone; tests must never reach a real one. Tests of the rule
    put the real check back."""
    from backend.services import android_devices
    monkeypatch.setattr(android_devices, "adb_root_active", lambda serial, client=None: False)
    monkeypatch.setattr(android_devices, "_root_cache", {})
    # Nor whether the phone is still starting up: a test's phone has long finished booting.
    monkeypatch.setattr(android_devices, "phone_startup_state", lambda serial, client=None: None)
    monkeypatch.setattr(android_devices, "_starting_cache", {})
    monkeypatch.setattr(android_devices, "_starting_seen", {})
    # Nor the connection check, which lists this machine's real phones: a test's phone is never unplugged
    # unless the test says so.
    monkeypatch.setattr(android_devices, "phone_connected_now", lambda serial, client=None: None)
    monkeypatch.setattr(android_devices, "_offline_cache", {})
    monkeypatch.setattr(android_devices, "_listing", None)
    monkeypatch.setattr(android_devices, "_offline_since", {})
    monkeypatch.setattr(android_devices, "_shared_client", None)


@pytest.fixture(autouse=True)
def no_delayed_central_reports(monkeypatch):
    """Saving the proxy pool schedules a report to the central server. Tests never send one later, from a
    timer, to whatever server this machine's own data/central_server.json points at."""
    from backend.services import central_server
    monkeypatch.setattr(central_server, "report_soon", lambda delay=None: None)


@pytest.fixture(autouse=True)
def reset_gemini_key_pool():
    """Gemini key rests live in memory; a key limited in one test must not rest in the next."""
    from backend.services.ai.key_pool import POOL
    POOL.state.clear()
    yield
    POOL.state.clear()


@pytest.fixture(autouse=True)
def isolated_phone_manager_library(tmp_path):
    """Account notes are kept on the identity in Phone Manager's library; each test gets its own,
    never this PC's."""
    from backend.modules.phone_manager import library
    original = library.LIBRARY_DIR
    library.reset_for_tests(tmp_path / "phone_manager_library")
    yield
    library.reset_for_tests(original)
