"""The launch snapshot shared by the task and its behavior session."""

import json

from .runtime_paths import profiles_dir


_snapshot = None


def load_from_stream(profile_id, stream):
    global _snapshot
    value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("Runner context must be an object")
    _snapshot = profile_id, value


def read(profile_id, *, profiles_root=None):
    if profiles_root is None and _snapshot is not None:
        expected, value = _snapshot
        if profile_id != expected:
            raise ValueError("Runner context belongs to a different profile")
        return value

    # Standalone invocations still use the account store while Phase 2 keeps JSON.
    from backend.stores import accounts

    return accounts.read((profiles_root if profiles_root is not None else profiles_dir()) / profile_id)
