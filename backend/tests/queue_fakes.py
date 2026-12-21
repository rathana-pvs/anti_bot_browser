"""Test helper: replace every queue loader of a module with one fake."""


def patch_queue_loads(monkeypatch, module, loader):
    """Patch load_posting_queue and, where the module has them, load_recent_queue and
    load_queue_for, so a test's fake queue is what every code path reads."""
    monkeypatch.setattr(module, "load_posting_queue", loader)
    if hasattr(module, "load_recent_queue"):
        monkeypatch.setattr(module, "load_recent_queue", lambda *args, **kwargs: loader())
    if hasattr(module, "load_queue_for"):
        monkeypatch.setattr(module, "load_queue_for", lambda execution_id: loader())
