"""Persisted, exclusive ownership of automation profile containers."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import tempfile
import threading
import time
import uuid
import psutil

from backend.config import DATA_DIR, MANAGER_INSTANCE_ID
from backend.db.runtime import database_for
from backend.stores import sql_ownership

OWNERS_FILE = DATA_DIR / 'container_owners.json'
LOCK_FILE = DATA_DIR / 'container_owners.lock'
OWNER_TOKEN = ContextVar('automation_container_owner', default=None)
_LOCAL_LOCK = threading.RLock()
HEARTBEAT_SECONDS = 90
HARD_DEADLINE_SECONDS = 30 * 60
HANDOFF_SECONDS = 120
SHUTTING_DOWN = False
UPDATE_MAINTENANCE = False

@contextmanager
def _locked():
    if database := database_for("accounts", OWNERS_FILE):
        with database.transaction(), _LOCAL_LOCK:
            yield
        return
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with _LOCAL_LOCK, LOCK_FILE.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            if not stream.read(1):
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

def _read():
    if database := database_for("accounts", OWNERS_FILE):
        return sql_ownership.load(database)
    if not OWNERS_FILE.exists():
        return {}
    with OWNERS_FILE.open() as stream:
        return json.load(stream)  # Fail closed on corrupt ownership data.

def _write(owners):
    if database := database_for("accounts", OWNERS_FILE):
        sql_ownership.save(database, owners)
        return
    OWNERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=OWNERS_FILE.parent, prefix='.container-owners-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(owners, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, OWNERS_FILE)
    finally:
        if os.path.exists(path):
            os.unlink(path)

def acquire(profile_id, execution_id, token=None, deadline_seconds=None):
    if SHUTTING_DOWN:
        raise RuntimeError("Manager is shutting down")
    token = token or uuid.uuid4().hex
    now = time.time()
    with _locked():
        if UPDATE_MAINTENANCE:
            raise RuntimeError("App update maintenance: execution admission is paused")
        owners = _read()
        old = owners.get(profile_id)
        if old and not (old['state'] == 'handoff' and old['execution_id'] == execution_id):
            raise RuntimeError('Scheduler could not claim execution: container_owned')
        owners[profile_id] = dict(token=token, execution_id=execution_id,
            manager_id=MANAGER_INSTANCE_ID, backend_pid=os.getpid(),
            backend_start_time=psutil.Process().create_time(),
            state='active', used=bool(old and old.get('used')),
            heartbeat_expires_at=now + HEARTBEAT_SECONDS,
            hard_deadline_at=now + (deadline_seconds or HARD_DEADLINE_SECONDS))
        _write(owners)
    return token


def set_update_maintenance(enabled, tasks):
    """Freeze admission atomically with owner acquisition; never persist a pause."""
    global UPDATE_MAINTENANCE
    with _locked():
        if enabled:
            active = any(record.get('lifecycle_active') or record.get('status') in
                         {'running', 'preparing', 'publishing'} for record in tasks.values())
            if active or _read():
                raise RuntimeError('Wait for active automation, live broadcasts, and cleanup before updating')
        UPDATE_MAINTENANCE = bool(enabled)
    return UPDATE_MAINTENANCE

def mark_used(profile_id, token):
    with _locked():
        owners = _read()
        owner = owners.get(profile_id)
        if not owner or owner['token'] != token or owner['state'] != 'active':
            raise RuntimeError('Container ownership lost before use')
        owner['used'] = True
        _write(owners)

def heartbeat(profile_id, token):
    with _locked():
        owners = _read()
        owner = owners.get(profile_id)
        if not owner or owner['token'] != token or owner['state'] != 'active':
            return False
        now = time.time()
        if now >= owner['hard_deadline_at']:
            return False
        owner['heartbeat_expires_at'] = now + HEARTBEAT_SECONDS
        _write(owners)
        return True

def handoff(profile_id, token, seconds=HANDOFF_SECONDS, execution_id=None):
    """Keep the container for the next execution; `execution_id` names it when it differs."""
    with _locked():
        owners = _read()
        owner = owners.get(profile_id)
        if not owner or owner['token'] != token or owner['state'] != 'active':
            return False
        owner['state'] = 'handoff'
        if execution_id:
            owner['execution_id'] = execution_id
        owner['heartbeat_expires_at'] = time.time() + seconds
        _write(owners)
        return True

def snapshot():
    with _locked():
        return _read()

async def release(profile_id, token, stop):
    if not token:
        return {'stopped': False, 'reason': 'no_ownership'}
    with _locked():
        owners = _read()
        owner = owners.get(profile_id)
        if not owner or owner['token'] != token:
            return {'stopped': False, 'reason': 'ownership_changed'}
        if owner['state'] == 'stopping':
            return {'stopped': False, 'reason': 'cleanup_in_progress'}
        if not owner.get('used'):
            del owners[profile_id]
            _write(owners)
            return {'stopped': False, 'reason': 'container_not_used'}
        owner['state'] = 'stopping'
        owner['cleanup_started_at'] = time.time()
        _write(owners)
    try:
        result = await stop(profile_id)
    except BaseException as error:
        with _locked():
            owners = _read()
            owner = owners.get(profile_id)
            if owner and owner['token'] == token:
                owner['state'] = 'cleanup_failed'
                owner['cleanup_error'] = str(error)
                _write(owners)
        raise
    with _locked():
        owners = _read()
        if owners.get(profile_id, {}).get('token') == token:
            del owners[profile_id]
            _write(owners)
    return result

def _extend_live_owner(profile_id, token, now):
    """Renew a heartbeat that lapsed while this manager's worker kept running."""
    with _locked():
        owners = _read()
        owner = owners.get(profile_id)
        if (not owner or owner['token'] != token or owner['state'] != 'active'
                or now >= owner['hard_deadline_at']):
            return False
        owner['heartbeat_expires_at'] = now + HEARTBEAT_SECONDS
        _write(owners)
        return True


async def recover(stop, terminate, force=False, worker_alive=None):
    """Stop workers and containers whose owner died, expired or failed cleanup.

    `worker_alive(profile_id, token)` says whether this manager still runs that
    owner's worker. A lapsed heartbeat then means a slow backend, not a dead
    one: the owner is renewed instead of killing a post mid-publication. The
    absolute deadline and the worker silence limit still bound a stuck worker.
    """
    now = time.time()
    doomed = []
    for profile_id, owner in snapshot().items():
        orphan = owner['manager_id'] != MANAGER_INSTANCE_ID
        if orphan and owner.get('backend_pid') and not force:
            try:
                process = psutil.Process(owner['backend_pid'])
                if process.is_running() and process.create_time() == owner.get('backend_start_time'):
                    continue  # Another live manager owns this profile.
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                continue  # Ownership cannot safely be disproved.
        expired = now >= min(owner['heartbeat_expires_at'], owner['hard_deadline_at'])
        if not (force or orphan or expired or owner['state'] == 'cleanup_failed'):
            continue
        if (expired and not force and not orphan and owner['state'] == 'active'
                and now < owner['hard_deadline_at'] and worker_alive is not None
                and worker_alive(profile_id, owner['token'])
                and _extend_live_owner(profile_id, owner['token'], now)):
            continue
        # A prior backend may have died during Stop; resume its persisted cleanup.
        if owner['state'] == 'stopping':
            if not orphan and not force and now - owner.get('cleanup_started_at', now) < 300:
                continue
            with _locked():
                owners = _read()
                current = owners.get(profile_id)
                if current and current['token'] == owner['token']:
                    current['state'] = 'cleanup_failed'
                    _write(owners)
        doomed.append((profile_id, owner['token']))
    # Signal every expired worker before any slow container stop, so a worker
    # queued behind other cleanups cannot reach an irreversible click meanwhile.
    for profile_id, token in doomed:
        try:
            await terminate(profile_id, token)
        except Exception:
            pass  # Container stop still proceeds when worker termination fails.
    for profile_id, token in doomed:
        try:
            await release(profile_id, token, stop)
        except Exception:
            pass  # Persisted failure is retried on the next watchdog sweep.


def import_legacy_owners(queue):
    """Migrate queue-owned containers created before the central controller."""
    with _locked():
        owners = _read()
        for batch in queue.get('daily_batches', []):
            for post in batch.get('posts', []):
                for execution in post.get('executions', []):
                    profile_id = execution.get('profile_id')
                    if not profile_id or profile_id in owners or execution.get('container_owner_schema') == 1 or not execution.get('automation_container_owned'):
                        continue
                    execution['container_owner_schema'] = 1
                    owners[profile_id] = dict(token=uuid.uuid4().hex,
                        execution_id=execution.get('execution_id'), manager_id='legacy',
                        state='cleanup_failed', used=True, heartbeat_expires_at=0,
                        hard_deadline_at=0)
        _write(owners)
