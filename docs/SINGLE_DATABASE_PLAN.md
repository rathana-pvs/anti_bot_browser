# Single Database Plan

Move the app's data out of many JSON files and several separate SQLite files into **one SQLite
database**, `data/app.sqlite3`. Every module reads and writes through one access layer, so each
fact is stored once and modules can't drift apart.

Implementation on `codex/single-database` includes the shared account, proxy, ownership and
reservation cutover, SQL queue and libraries, and authenticated desktop change events. A private
copy of the installed runtime passed forward cutover, reverse cutover, and re-import with valid
foreign keys and matching counts. The rehearsal read the installed runtime without modifying
its data.

The live runtime moved to all five database domains on December 21, 2026 with desktop version
3.2.2. Verification found 106 visible accounts, 90 proxies, 8,843 queue executions, 1,113 backup
records and 102 Pages. Backend startup and the local change stream passed with dispatch paused.
The pre-cutover backup, retired files and previous desktop binaries are retained for rollback.

The 60-second Phase 4 benchmark passed the 50 ms write p99 target with 20 writers and two
full-queue readers over 8,843 executions. The original workload improved from 85.28 ms to
15.31 ms at p99. A second run that changed stage history, evidence and heartbeat values on
every cycle reached 23.67 ms at p99. Both runs finished without SQLite lock errors. Phase 6
retains rollback paths and the retired files during the release window.

The private-copy rehearsal also exercised backend startup, then reversed and re-imported all
five domains. The whole-queue save and account listing medians were 364 ms and 42 ms in that
rehearsal. The Phase 0 report measured 276 ms and 23 ms for those same operations. The
50 ms gate measures the individual executor updates covered by the concurrent benchmark.

Release checks passed for the backend, automation, frontend, Rust, and reliability suites.
The unsigned Debian and AppImage bundles built successfully. The frozen backend applied both
bundled SQL migrations on a fresh private runtime, and the source package passed checksum and
privacy validation.

Plan revision 3. Revision 2 took in a
first review (resumable cutover, rollback against current history, desktop entry points, queue
fencing and admission, container ownership, import rules, stable device IDs, external operations,
credentials). Revision 3 takes in a second review: tokens revoked when a lease ends, local fencing
kept apart from cloud tokens, desktop publish intents, resumable reverse cutover with a fixed
rollback order, non-queue container owners, phone reservations and maintenance jobs in the
database, terminal detachment, a read-only Phase 0, and a race-free event reconnect. One point
was declined: the proxy-cap identity-sharing exception stays (§4.3). §12 maps every review point
to its answer. §10 covers speed and parallel work.

---

## 1. Why: what goes wrong today

### 1.1 Where data lives now

| Store | Holds | Direct users |
|---|---|---|
| `profiles/<id>/config.json` | account: name, surface, Facebook UID, phone binding (`runtime`), proxy copy (`network`), fingerprint, behaviour, automation, container status | **35** Python files, plus `scripts/run_profile.sh` (reads, and writes container status back) and Tauri runtime discovery (`main.rs`) |
| `data/posting_queue.json` | `daily_batches → posts → executions` (by `execution_id`, with status, stage, scheduler lease) | **22** |
| `data/queue_details/<execution_id>.json` | logs and telemetry of finished executions | `queue_service` |
| `data/queue_archive/<YYYY-MM>.json` | batches archived after `QUEUE_ARCHIVE_DAYS`, with their logs | `storage_housekeeping` |
| `data/phone_reservations.json` | one holder per physical phone (`auto` / `review` / `interrupted`, holder pid and start time) | `core/resources/phone_reservations` |
| `data/maintenance_jobs.json` | Phone Manager maintenance jobs (backup, restore, flash): worker pid, start time, stage | `core/jobs/maintenance_jobs` |
| `data/worker/publish-intents/<execution_id>.json` | durable "publish clicked" marker, written `O_EXCL` + fsync before an irreversible action (cloud executions only today) | `automation/engine/cloud_publish_guard.py`, worker |
| `proxies/proxy_pool.json` | proxies (`lease_id`, `source_id`, `replaced_by`, `held_by_phone`, `lease_ended`, geo fields…), plus a copy of which accounts use each one (`profile_ids`) | **15**, plus the Tauri setup check |
| `data/android_devices.json` | phones, keyed by serial, with merged USB/wireless `aliases` | 2 |
| `data/manager_settings.json` | app settings | 3, plus the Tauri setup check |
| `data/container_owners.json` + `.lock` | container ownership state machine: `execution_id`, `token`, process start, `heartbeat_expires_at`, `hard_deadline_at`, `handoff`, `cleanup_*` states | `container_lifecycle` |
| `data/pc_identity.json`, `data/phone_manager.json`, `data/profile_groups.json` | small per-machine records | 1–2 each |
| `data/phone_manager/backups/library.sqlite3` | identities (with credentials), observations, backups, restores, folders | phone_manager |
| `data/page_manager/pages.sqlite3` | Pages, admins (by UID), follower history, Page restores | page_manager |
| `data/reel_creator/creator.sqlite3`, `websites.sqlite3`, `api-idempotency.sqlite3` | separate features | their own modules |
| `data/worker/journal.sqlite3` | cloud worker attempts, events, publish intents | worker |
| Hybrid's `library.sqlite3` | an external app's backups | read-only, not ours |
| `data/backend-service.lock` | which backend process owns the data root | `runtime_service` |

### 1.2 Why it drifts

1. **The same fact is written in two places.**
   - Account↔proxy: the account's `network.proxy_id` *and* the proxy's `profile_ids`.
   - Proxy credentials: in `proxy_pool.json` *and* copied into every account's
     `network.proxy_host/port/user/pass/type`.
   - Account↔UID: `config.json` holds `account.facebook_uid`, while identities, backups and Page
     admins in SQLite refer to the same UID.
2. **No transaction spans several files.** A crash between two writes leaves one file updated and
   the other not. A proxy replace writes the pool, then N account configs.
3. **Several processes write.** File locks cover some writes but not all; the launcher script
   writes `config.json` while the backend may be writing it too.
4. **Every reader parses the file its own way.**
5. **Rules live in code, not in the data.**

---

## 2. Goals and non-goals

**Goals**
- One source of truth for each fact. Links are IDs; reverse lists are queries.
- Changes that span modules commit together or not at all.
- AGENTS.md rules enforced by the database where SQL can express them.
- Every current safety behaviour kept exactly: uncertain-publication handling, fencing,
  admission, reservations, the ADB root rule, container ownership.
- Cutover that survives a crash at any point and resumes, one domain at a time.
- Rollback that never loses history the worker has already reported.
- Fresh installs, upgrades and an independently managed worker all keep working.

**Non-goals**
- Storing browser profile directories or backup archives in the database.
- Writing to Hybrid's library.
- Merging the worker journal. It stays separate; reconciliation with it is defined (§6.4).
- A server database such as Postgres.

---

## 3. Architecture

### 3.1 Overview

```
                ┌──────────────────────────────────────────────────┐
 manager-app ◄──┤  /api/events  (authenticated streaming fetch,    │
   (React)  ───►│  desktop-local, not forwarded by the gateway)    │
                │  FastAPI routers                                 │
                └───────────────┬──────────────────────────────────┘
                                │
                ┌───────────────▼──────────────────────────────────┐
                │  Services / modules                              │
                └───────────────┬──────────────────────────────────┘
                                │ only via store functions
                ┌───────────────▼──────────────────────────────────┐
                │  Stores (one owner per table)                    │
                │  accounts · devices · proxies · queue · settings │
                │  containers · operations · cutover               │
                │  phone_manager.library · page_manager.library    │
                └───────────────┬──────────────────────────────────┘
                                │ transaction(), changed()
                ┌───────────────▼──────────────────────────────────┐
                │  backend/db/core                                 │
                └───────────────┬──────────────────────────────────┘
                                ▼
                     data/app.sqlite3 (WAL, synchronous=FULL)

  Writer: the backend process that holds data/backend-service.lock (desktop sidecar or the
          independently managed worker service — whichever owns the data root).
  No database access: automation runners, the Docker launcher, browser containers. They get a
          run context from the backend and report back through the loopback API.
  Separate on purpose: worker journal · browser profile folders · backup archives · Hybrid
```

### 3.2 Code layout

```
backend/db/
  core.py        connect(), transaction() with savepoints, changed(), on_change()
  migrate.py     per-module migrations, schema_versions table, run at startup
  events.py      after-commit topics → listeners (errors isolated) → event stream
  cutover.py     per-domain cutover state machine (§6)
  importer.py    reads legacy stores, --dry-run drift report, per-domain import
  legacy.py      export current rows back to the legacy format, per domain (§6.3)
  reconcile.py   queue ↔ worker journal ↔ publish intents reconciliation (§6.4)
  backup.py      SQLite-aware backups (sqlite3 backup API, never file copies of a live DB)
backend/stores/
  accounts.py · devices.py · proxies.py · queue.py · settings.py
  containers.py  container ownership state machine
  operations.py  external operations: intent → outcome → settlement (§3.7)
backend/run_context.py   builds what runners and the launcher receive (§5.2)
backend/routers/events.py
```

### 3.3 The database core

```python
DB_PATH = DATA_DIR / "app.sqlite3"

def connect() -> sqlite3.Connection:
    """One connection per thread, in the writer process only."""
    # The database and its -wal/-shm sidecars are created under umask 0o077, so they are 0600
    # from the first byte (§9).
    # isolation_level=None; PRAGMAs on every connection:
    #   foreign_keys=ON, busy_timeout=30000, synchronous=FULL
    # journal_mode=WAL is set once, when migrate.py creates or opens the database, and checked
    # at startup (it is persistent in the file).

@contextmanager
def transaction():
    """Outermost call: BEGIN IMMEDIATE … COMMIT.
    Nested call: SAVEPOINT sp_n … RELEASE sp_n. If the nested block raises, it rolls back to its
    savepoint before the exception leaves it. A caller that catches the exception therefore
    never commits half of a failed store call.
    Change topics from rolled-back savepoints are discarded; the rest are sent after COMMIT."""

def changed(topic: str, key: str | None = None) -> None: ...

def on_change(listener) -> None:
    """Listeners run after COMMIT. Each runs in its own try/except; an error is logged and never
    affects the commit, the caller, or other listeners."""
```

Rules:
- `BEGIN IMMEDIATE` takes the write lock at the start, so check-then-write logic can't race.
- **No ADB, Docker, network calls or sleeps inside a transaction.** Slow external work follows
  the operations pattern in §3.7.
- **Durability: `synchronous=FULL` for the whole database.** Write volume is small (accounts,
  queue state changes, settings), so the cost is negligible, and a committed queue claim or
  publish-intent link survives a power loss. A test asserts the PRAGMA on every connection.
- There is one writer process. Other processes don't open the database (§5).

### 3.4 Migrations

```sql
CREATE TABLE schema_versions (module TEXT PRIMARY KEY, version INTEGER NOT NULL);
```

Each store or module registers ordered SQL steps. At startup, while holding
`backend-service.lock`, `migrate.py`:
1. Takes a backup with the SQLite backup API to `data/db-backups/app-<timestamp>.sqlite3` (0600)
   if any step is pending.
2. Applies pending steps per module in dependency order (`devices`, `proxies` → `accounts` →
   `containers`, `queue`, `operations`), each in its own transaction.
3. Refuses to start if the database is newer than the code.

### 3.5 Store pattern

A store is a plain module of functions. It owns its tables, returns plain `dict`s, and keeps the
response shapes the API returns today (for example `profile_ids` on a proxy, now derived).

Rules for every module:
1. Write only to your own tables; change another module's data by calling its store.
2. Refer to other modules by ID with a foreign key. Never keep a copy of their data.
3. No reverse lists; use a query or a `VIEW`.
4. Multi-step changes go in `transaction()`; nested store calls become savepoints.
5. Call `changed(topic, key)` for each row you write.
6. Guard tests (§8) fail on direct legacy-file access or SQL against another module's tables.

### 3.6 Cross-module transactions

Flows that touch several stores and **no external system** become one transaction:

```python
with transaction():
    phone_manager.library.observe(phone_device_id, user_id, serial, uid, how=READ)
    accounts.bind_uid(profile_id, uid, expect_android_user_serial=serial)
```

Flows that change something outside the database (a phone, Webshare, Docker) use §3.7.

### 3.7 External operations: intent, outcome, settlement

A database rollback can't undo a restore already written to a phone or a proxy Webshare already
replaced. So every such flow records what it means to do and what actually happened, and settles
the database separately, in a step that can be retried without repeating the external action.

`operations` replaces `data/maintenance_jobs.json` (the existing job fields — worker pid, worker
start time, stage — move into `intent`/`outcome`), and phone reservations move into the database
in the same phase (§3.7.1), so taking a reservation and recording the intent are one transaction.
There is no partial state across the database and a file to repair.

```sql
CREATE TABLE operations (
  id            TEXT PRIMARY KEY,                 -- the job id
  kind          TEXT NOT NULL,                    -- phone_restore | phone_backup | webshare_replace | proxy_move | …
  state         TEXT NOT NULL CHECK (state IN
                  ('intent','external_running','external_done','external_failed',
                   'needs_review','settled','abandoned')),
  intent        TEXT NOT NULL,                    -- JSON: inputs, expected device/user/serial, expected UID
  outcome       TEXT,                             -- JSON: what was observed after the external step
  reservations  TEXT NOT NULL DEFAULT '[]',       -- JSON: account / phone reservations still held
  attempts      INTEGER NOT NULL DEFAULT 0,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL
);
CREATE INDEX operations_open ON operations(state) WHERE state NOT IN ('settled','abandoned');
```

Flow:
1. **Intent** (transaction): write the operation row and take its reservations through the same
   account/phone lock and admission code desktop and cloud work already share.
2. **External step** (no transaction): run the restore or replacement. Before touching a phone,
   call `android_devices.ensure_not_rooted`. If ADB runs as root, the operation waits in
   `intent` and does not fail, the same as queued jobs today.
3. **Outcome** (transaction): record what was observed (`external_done` / `external_failed` /
   `needs_review`).
4. **Settle** (transaction): apply the database changes from the recorded outcome, release
   reservations, mark `settled`. Settling reads only the stored outcome, so it can be retried
   any number of times.

At startup, open operations are resumed: `external_done` rows settle; `needs_review` rows keep
their reservations (the phone stays reserved, as a restore that needs review does today) until a
person resolves them; `external_running` rows are re-observed before anything else happens on
that phone or proxy. A Webshare replacement records one sub-entry per account move in `outcome`,
so a partly finished replacement settles the moves that happened and leaves the rest pending.

#### 3.7.1 Phone reservations

```sql
CREATE TABLE phone_reservations (
  device_id       TEXT PRIMARY KEY REFERENCES devices(id),   -- one holder per physical phone
  holder          TEXT NOT NULL,                             -- job / execution holder id
  profile_id      TEXT REFERENCES accounts(profile_id),
  recovery        TEXT NOT NULL CHECK (recovery IN ('auto','review','interrupted')),
  attempt_id      TEXT,
  process_pid     INTEGER,
  process_started REAL,                                      -- guards against pid reuse
  acquired_at     REAL NOT NULL,
  updated_at      REAL NOT NULL
);
```

- Keyed by the stable `device_id`, so a reservation taken under a Wi-Fi alias holds the phone over
  USB — the same guarantee the identity resolver gives today.
- The backend keeps its in-memory copy as the fast path, written through to this table in the
  same transaction as the operation or queue claim that takes it.
- Startup settlement is unchanged: a holder process still alive (pid + start time) keeps the
  reservation; once it is gone, `auto` is released (queue recovery decides what happened) and
  `review` becomes `interrupted` and keeps the phone until a person clears it.
- Moves in **Phase 3**, with devices.

#### 3.7.2 Maintenance worker start and the root rule (unchanged)

The existing order is kept exactly, now with database steps:
1. Transaction: take the phone reservation (`review`) and write the operation row.
2. Prepare staging, spawn the worker. The worker waits on stdin and exits without touching the
   phone if stdin closes before authorization, even if the backend dies right after spawn.
3. Transaction: record worker pid and start time on the operation and the reservation.
4. Send `start` to the worker.
5. Any failure before step 4: close stdin, wait for the worker, mark the operation failed, discard
   staging, release the reservation — in that order, the last two in one transaction.

A backup that needs root holds the phone's reservation for the whole job, starts only the user it
reads with Facebook stopped, and starts no other user while ADB is root. Every queued job and
operation on that phone waits (does not fail) until `ensure_not_rooted` passes.

### 3.8 Change events and the UI

- `GET /api/events` streams `{"topic": …, "keys": […]}` after each commit.
- **Authentication:** native `EventSource` can't send `X-Manager-Token`, so the client uses
  `fetch()` with the header and reads the response body as a stream.
- **Desktop-local only:** the endpoint is loopback-only, and `web_gateway` explicitly refuses
  `/api/events` (an exclusion before its `BACKEND_PREFIXES` forwarding), with a test.
- **Commit sequence:** every commit that calls `changed()` increments `change_seq` (a row in
  `settings`) inside the same transaction. Each event carries its `seq`; every snapshot response
  (a panel's list call) carries the `seq` it was read at.
- **Reconnect without a race:** the client (1) opens the stream first and buffers events,
  (2) loads the panel snapshot, (3) drops buffered events with `seq ≤ snapshot.seq`, and
  (4) reloads once more if any buffered event is newer. A commit that lands during the load is
  therefore never missed. Events stay hints to reload, never the data.
- **Multi-topic panels** (Phone Manager depends on `accounts`, `devices`, `operations`; Page
  Manager on `pages`, `accounts`, `backups`) subscribe to every topic they render. Polling is
  removed from a panel only after a test shows its topic list covers everything it shows.

---

## 4. Schema

Times are `REAL` Unix seconds; the API keeps its current formats. JSON columns hold data that is
read as a whole and never queried by field.

### 4.1 Settings

```sql
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);   -- value is JSON
```

### 4.2 Devices: stable ID, unique aliases

The ADB serial is not a stable key: one phone has a USB serial and a wireless `ip:port` serial,
and the app already merges them. So a device gets its own ID and its serials are aliases.

```sql
CREATE TABLE devices (
  id          TEXT PRIMARY KEY,                    -- 'pc', or 'phone-<uuid>' assigned once
  kind        TEXT NOT NULL CHECK (kind IN ('pc','phone')),
  label       TEXT,
  hardware_id TEXT,                                -- stable hardware serial when ADB reports one
  settings    TEXT NOT NULL DEFAULT '{}',          -- JSON: auto_warming, active_hours, …
  merged_into TEXT REFERENCES devices(id),         -- set when two rows turn out to be one phone
  first_seen  REAL, last_seen REAL
);
CREATE UNIQUE INDEX devices_hardware ON devices(hardware_id) WHERE hardware_id IS NOT NULL;

CREATE TABLE device_aliases (
  alias      TEXT PRIMARY KEY,                     -- an ADB serial (USB or ip:port); unique
  device_id  TEXT NOT NULL REFERENCES devices(id),
  first_seen REAL NOT NULL, last_seen REAL NOT NULL
);
```

Resolving a connected serial: look up `device_aliases`; if unknown, match by `hardware_id` (and
the existing merge rules in `android_devices.py`), then add the alias to that device. Only if
nothing matches is a new device created. Merging two device rows found to be one phone happens in
one transaction: accounts move to the surviving ID (allowed only for this merge, see §4.4), the
per-phone unique indexes are checked, and a conflict (two active accounts on one Android user or
one UID twice) stops the merge and is shown for review rather than resolved silently. Live state
(connected, rooted, health) is not stored.

### 4.3 Proxies

```sql
CREATE TABLE proxies (
  id            TEXT PRIMARY KEY,
  type          TEXT NOT NULL,
  host          TEXT NOT NULL,
  port          INTEGER NOT NULL,
  username      TEXT NOT NULL DEFAULT '',           -- '' not NULL, so the unique index works
  password      TEXT NOT NULL DEFAULT '',
  source_id     TEXT,                               -- proxy_sources: webshare, central, manual, …
  lease_id      TEXT,                               -- central-server lease
  lease_ended   REAL,                               -- the central server ended the lease
  central_name  TEXT,
  held_by_phone INTEGER NOT NULL DEFAULT 0,         -- placeholder on a secondary PC (no password)
  replaced_by   TEXT REFERENCES proxies(id),        -- replacement link
  geo           TEXT NOT NULL DEFAULT '{}',         -- JSON: country, region, city, timezone, geo_source,
                                                    --   geo_checked_at, geo_last_error, exit_ip
  health        TEXT NOT NULL DEFAULT '{}',         -- JSON: latency_ms, reachable, last_checked, quality
  group_name    TEXT,
  extra         TEXT NOT NULL DEFAULT '{}',         -- JSON: any pool field not modelled above
  status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','retired')),
  created_at    REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX proxies_endpoint ON proxies(host, port, username) WHERE status = 'active';

-- Which accounts count toward a proxy's cap. One definition, used by assign() and the view.
CREATE VIEW proxy_members AS
  SELECT proxy_id, profile_id, surface FROM accounts
  WHERE proxy_id IS NOT NULL AND status NOT IN ('deleted','historical');

CREATE VIEW proxy_usage AS                           -- also builds the `profile_ids` response
  SELECT p.id AS proxy_id, COUNT(m.profile_id) AS used,
         COALESCE(json_group_array(m.profile_id) FILTER (WHERE m.profile_id IS NOT NULL), '[]') AS profile_ids
  FROM proxies p LEFT JOIN proxy_members m ON m.proxy_id = p.id GROUP BY p.id;
```

Ordinary assignments keep today's behaviour. Confirmed identity-sharing imports follow the
exception below.

```python
def assign(profile_id, proxy_id):
    with transaction() as db:
        proxy = _get_active(db, proxy_id)                       # retired → refuse
        if _already_member(db, proxy_id, profile_id):
            return                                              # existing holders always stay,
                                                                # even over a lowered cap
        _check_source_rules(proxy, account)                     # central lease, lease_ended,
                                                                # held_by_phone, source/surface rules
        if _members(db, proxy_id) >= settings.get_int("accounts_per_proxy", 1):
            raise ProxyFull(proxy_id)                           # the cap applies only to new members
        db.execute("UPDATE accounts SET proxy_id=?, updated_at=? WHERE profile_id=?", …)
```

The cap counts PC and phone accounts alike, through `proxy_members`. Accounts no longer copy
host/port/user/password; code that needs them joins `proxies`.

**Identity-sharing exception (kept, deliberately).** Today, when a phone user holds a Facebook
identity that is already an account elsewhere, the import asks for confirmation and then joins
the *owner's* proxy even above the cap (`share_identity=True`, recorded as
`shares_identity_with`; tested in `test_an_identity_already_an_account_elsewhere_asks_for_the_same_proxy`).
One identity should show Facebook one IP, so the share must land on the owner's proxy, and with the
default cap of 1 that proxy is always full. Applying the cap here would make identity sharing
impossible, so `assign()` keeps the exception, explicitly:

```python
if share_identity_with:                                   # confirmed by the person
    owner = accounts.get(share_identity_with)
    require(owner.proxy_id == proxy_id and owner.facebook_uid == account.facebook_uid)
    require(owner.device_id != account.device_id)         # never two users of one phone
    # allowed above the cap: same identity, same IP
elif _members(db, proxy_id) >= cap:
    raise ProxyFull(proxy_id)
```

`shares_identity_with` becomes a column (`TEXT REFERENCES accounts(profile_id)`). `AGENTS.md`
documents the exception for confirmed phone imports with the same verified UID on different devices.

### 4.4 Accounts

```sql
CREATE TABLE accounts (
  profile_id        TEXT PRIMARY KEY,
  name              TEXT NOT NULL,
  surface           TEXT NOT NULL CHECK (surface IN ('pc','phone')),
  device_id         TEXT NOT NULL REFERENCES devices(id),
  android_user      INTEGER,
  android_user_serial INTEGER,
  android_user_name TEXT,
  facebook_uid      TEXT,
  facebook_name     TEXT,
  email             TEXT,
  proxy_id          TEXT REFERENCES proxies(id) ON DELETE SET NULL,
  shares_identity_with TEXT REFERENCES accounts(profile_id),   -- confirmed identity share (§4.3)
  network_mode      TEXT NOT NULL DEFAULT 'proxy',
  group_name        TEXT,
  status            TEXT NOT NULL DEFAULT 'active' CHECK (status IN
                      ('active','on_hold','review','detached','historical','deleted')),
  review_reason     TEXT,                            -- why an imported row needs a person
  hold              TEXT,                            -- JSON: account_hold details
  container         TEXT NOT NULL DEFAULT '{}',      -- JSON: vnc_port, ws_port, last launcher status (PC)
  environment       TEXT NOT NULL DEFAULT '{}',      -- JSON
  behavior          TEXT NOT NULL DEFAULT '{}',      -- JSON
  android           TEXT NOT NULL DEFAULT '{}',      -- JSON
  extra             TEXT NOT NULL DEFAULT '{}',      -- JSON: every config key not modelled above
  source_snapshot   TEXT,                            -- JSON: the legacy record as imported, for review rows
  schema_version    INTEGER NOT NULL,
  configuration_revision INTEGER NOT NULL DEFAULT 0,
  created_at        REAL NOT NULL, updated_at REAL NOT NULL,
  CHECK (surface = 'pc'    AND device_id = 'pc' AND android_user IS NULL
      OR surface = 'phone' AND device_id <> 'pc'
         AND (android_user IS NOT NULL OR status IN ('detached','historical','review')))
);
```

Status meanings:
- `active`, `on_hold`: normal accounts; **on_hold still holds its phone user and UID**, so it is
  inside the unique indexes.
- `review`: imported in conflict with another row; kept with `source_snapshot` and
  `review_reason`, outside the unique indexes, never scheduled, until a person resolves it.
- `detached`: lost its phone user (Android user cleared), kept for history.
- `historical`: a minimal record created by the importer so history that names a missing account
  (queue executions, restores) keeps a valid foreign key. Never scheduled, never shown as an
  account.
- `deleted`: soft-deleted.

```sql
-- One account per Android user
CREATE UNIQUE INDEX accounts_one_per_user ON accounts(device_id, android_user)
  WHERE surface = 'phone' AND status IN ('active','on_hold');

-- Never the same Facebook UID on two users of one phone (phones only)
CREATE UNIQUE INDEX accounts_one_uid_per_phone ON accounts(device_id, facebook_uid)
  WHERE surface = 'phone' AND facebook_uid IS NOT NULL AND status IN ('active','on_hold');

CREATE UNIQUE INDEX accounts_vnc_port ON accounts(json_extract(container,'$.vnc_port'))
  WHERE surface = 'pc' AND status NOT IN ('deleted','historical');
CREATE INDEX accounts_proxy ON accounts(proxy_id);
CREATE INDEX accounts_uid   ON accounts(facebook_uid);

-- Surface is fixed; device_id changes only through a device merge (§4.2).
CREATE TRIGGER accounts_surface_fixed BEFORE UPDATE OF surface, device_id ON accounts
WHEN OLD.surface IS NOT NEW.surface
  OR (OLD.device_id IS NOT NEW.device_id
      AND (SELECT merged_into FROM devices WHERE id = OLD.device_id) IS NOT NEW.device_id)
BEGIN SELECT RAISE(ABORT, 'An account''s device is fixed; create a new account instead.'); END;

-- A Facebook UID is set once.
CREATE TRIGGER accounts_uid_set_once BEFORE UPDATE OF facebook_uid ON accounts
WHEN OLD.facebook_uid IS NOT NULL AND NEW.facebook_uid IS NOT OLD.facebook_uid
BEGIN SELECT RAISE(ABORT, 'This account already has a Facebook identity.'); END;

-- An Android user binding is set once; the only change allowed is clearing it on detach.
CREATE TRIGGER accounts_user_binding_fixed BEFORE UPDATE OF android_user, android_user_serial ON accounts
WHEN OLD.android_user IS NOT NULL
 AND NOT (NEW.android_user IS NULL AND NEW.status = 'detached')
 AND (NEW.android_user IS NOT OLD.android_user OR NEW.android_user_serial IS NOT OLD.android_user_serial)
BEGIN SELECT RAISE(ABORT, 'An account''s Android user is fixed.'); END;

-- Detachment is terminal. A detached account never gets an Android user again and never becomes
-- active; it may only be archived. Using the identity on another user means a new account.
CREATE TRIGGER accounts_detached_terminal BEFORE UPDATE ON accounts
WHEN OLD.status = 'detached'
 AND (NEW.status NOT IN ('detached','historical','deleted')
      OR NEW.android_user IS NOT NULL
      OR NEW.android_user_serial IS NOT OLD.android_user_serial)
BEGIN SELECT RAISE(ABORT, 'A detached account stays detached; create a new account.'); END;

-- A phone account that never had a user (imported 'review' row) gets one only by leaving review
-- through the review resolution, which checks the per-phone indexes like any new binding.
```

Settling a phone change checks the user is still the same one:

```python
def bind_uid(profile_id, uid, *, expect_android_user_serial: int):
    """Refuses unless the account's stored android_user_serial equals the serial read from the
    phone; a recreated Android user with the same number is a different user."""
```

### 4.5 Container ownership: the existing state machine

The table keeps every field and state `container_lifecycle` uses today, and every transition
requires the current token:

```sql
CREATE TABLE container_owners (
  profile_id           TEXT PRIMARY KEY REFERENCES accounts(profile_id),
  state                TEXT NOT NULL,              -- the existing states, unchanged (e.g. stopping,
                                                   --   cleanup_failed, handoff states)
  token                TEXT NOT NULL,              -- ownership token; changes on every new owner
  operation_id         TEXT NOT NULL,              -- whatever owns it: a queue execution id, a manual
                                                   --   automation id, a standalone Live id, a profile
                                                   --   export id — the value stored as execution_id today
  operation_kind       TEXT NOT NULL,              -- queue | manual | live | export | …
  queue_execution_id   TEXT REFERENCES queue_executions(execution_id),
                                                   -- set only when operation_kind = 'queue'; nullable.
                                                   -- Phase 3 creates the table without this FK;
                                                   -- Phase 4 rebuilds it with the FK (SQLite can't
                                                   -- add one with ALTER)
  manager_id           TEXT NOT NULL,              -- MANAGER_INSTANCE_ID of the owning backend
  backend_pid          INTEGER,
  backend_start_time   REAL,                       -- with backend_pid: is that manager still alive?
  used                 INTEGER NOT NULL DEFAULT 0, -- the container was actually started; unused
                                                   --   owners are dropped on release without a stop
  heartbeat_expires_at REAL NOT NULL,
  hard_deadline_at     REAL NOT NULL,
  handoff              TEXT,                       -- JSON
  cleanup_started_at   REAL,
  cleanup_error        TEXT,
  updated_at           REAL NOT NULL,
  CHECK (operation_kind = 'queue' OR queue_execution_id IS NULL)
);
```

Manual automation, standalone Live and profile export acquire ownership with no queue execution;
they keep working because the queue reference is optional and separate from `operation_id`.

Recovery keeps today's exact rules (`container_lifecycle.recover`):
- An owner from another manager (`manager_id` differs) whose backend is still alive
  (`backend_pid` + `backend_start_time` match, or access denied) is left alone unless forced.
- Expired means `now ≥ min(heartbeat_expires_at, hard_deadline_at)` — **whichever deadline comes
  first**.
- A `stopping` owner is resumed after 300 s (or at once if orphaned or forced).
- Release of an owner with `used = 0` deletes it without stopping anything.

```sql
-- Every transition is a compare-and-set on the token:
UPDATE container_owners SET state=:next, …, updated_at=:now
 WHERE profile_id=:profile AND token=:expected_token AND state=:expected_state;
-- 0 rows changed → the caller lost ownership and must stop.
```

Crash recovery keeps today's rules: an owner whose process is gone (pid and start time no longer
match) or whose heartbeat and hard deadline have passed is taken over only through the existing
recovery path, which runs Docker cleanup *outside* the transaction and then records the result
with a token-checked update. A crash during Docker stop leaves `cleanup_in_progress`, which the
next startup resumes rather than skips.

**Phase 3 vs Phase 4:** owner records move in Phase 3 while the queue still lives in JSON. The
importer copies today's `execution_id` into `operation_id`, infers `operation_kind` from its
format, and leaves `queue_execution_id` NULL with no foreign key yet. Phase 4 fills
`queue_execution_id` for queue owners and adds the foreign key; an owner naming an unknown
execution is reported and keeps working as a non-queue owner until it is released.

### 4.6 Queue

```sql
CREATE TABLE queue_batches (
  id TEXT PRIMARY KEY, day TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
);

CREATE TABLE queue_posts (
  id         TEXT PRIMARY KEY,
  batch_id   TEXT NOT NULL REFERENCES queue_batches(id) ON DELETE RESTRICT,
  type       TEXT NOT NULL,
  position   INTEGER NOT NULL,
  content    TEXT NOT NULL,                       -- JSON
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE queue_executions (
  execution_id    TEXT PRIMARY KEY,               -- preserved from the legacy queue, never regenerated
  post_id         TEXT NOT NULL REFERENCES queue_posts(id) ON DELETE RESTRICT,
  profile_id      TEXT NOT NULL REFERENCES accounts(profile_id),
  status          TEXT NOT NULL,                  -- the existing statuses, unchanged: pending, ready,
                                                  --   preparing, running, published, uncertain,
                                                  --   needs_review, failed, stopped, …
  stage           TEXT,
  stage_history   TEXT NOT NULL DEFAULT '[]',     -- JSON
  scheduler_lease TEXT,                           -- JSON: the existing lease record
  lease_owner     TEXT,                           -- who holds the local lease now; NULL = nobody
  lease_token     INTEGER NOT NULL DEFAULT 0,     -- LOCAL fencing token; increments on every claim
                                                  --   AND every release/revocation (below)
  attempt_id      TEXT,                           -- the worker journal's attempt, when cloud-run
  cloud_lease_token TEXT,                         -- the server-issued string token, stored verbatim;
                                                  --   never generated, changed or compared with the
                                                  --   local token
  intent_marker   TEXT,                           -- JSON: publish-intent marker mirrored from the
                                                  --   durable intent file (desktop and cloud)
  evidence        TEXT NOT NULL DEFAULT '[]',     -- JSON: publication evidence references
  detail          TEXT NOT NULL DEFAULT '{}',     -- JSON: error, result, warnings, telemetry_digest, …
  updated_at      REAL NOT NULL,
  UNIQUE (post_id, profile_id)
);
CREATE INDEX queue_exec_status  ON queue_executions(status);
CREATE INDEX queue_exec_profile ON queue_executions(profile_id, status);

CREATE TABLE queue_execution_logs (               -- replaces data/queue_details/*.json
  execution_id TEXT PRIMARY KEY REFERENCES queue_executions(execution_id) ON DELETE CASCADE,
  logs TEXT, telemetry TEXT, preparation_telemetry TEXT
);
```

**Admission is ported, not redesigned.** `queue_scheduler`'s rules move into `stores/queue`
unchanged in behaviour: `pending` and `ready` work under separate preparation and publishing
limits (`max_preparers`, `max_publishers`, `max_post_publishers`, `max_total_automation_tasks`),
cloud authorization, shared account and phone reservations, the ADB root wait, and resource
admission. The SQL only makes the existing decision atomic:

```python
def claim(execution_id, *, role, owner) -> int:          # role: 'prepare' | 'publish'
    with transaction() as db:
        row = _get(db, execution_id)
        decision = admission.decide(row, role, _active_leases(db), reservations)  # existing logic
        if not decision.allowed:
            return None
        return _set_claimed(db, execution_id, role, owner)  # lease_token += 1, returns new token
```

**Fencing on every write by an executor**, not only on claims: heartbeat, progress, stage
change, evidence, intent marker, completion and cleanup all check the token, the owner **and** a
state that mutation is allowed in:

```sql
UPDATE queue_executions SET … WHERE execution_id = :id
   AND lease_token = :token AND lease_owner = :me
   AND status IN (:states_allowed_for_this_mutation);
-- 0 rows → the caller no longer holds the lease; its write is dropped and logged, never applied.
```

| Mutation | Allowed states |
|---|---|
| heartbeat, progress, stage, evidence | `preparing`, `running` |
| intent marker | `running` |
| completion | `preparing`, `running` |
| cleanup note | `preparing`, `running`, `stopping` |

**Write authority ends with the lease.** Every transition that ends a lease — release, completion,
recovery to `uncertain` / `needs_review` / `failed`, expiry handling, cancellation — sets
`lease_owner = NULL` and **increments `lease_token`** in the same statement. A stale executor's
next write fails immediately, even before any new claim. Tests cover a write right after each kind
of revocation.

**Local and cloud tokens are separate.** `lease_token` is the scheduler's integer, owned by this
database. `cloud_lease_token` is the worker protocol's server-issued string (`Message.lease_token`
in `backend/worker/protocol.py`), stored as received and preserved across reconnects. Nothing local
ever derives one from the other; cloud messages are fenced by the worker with the cloud token, local
writes by the scheduler with the local token.

**Publish intents for desktop executions too.** Today the durable intent file is written only for
cloud executions (`cloud_publish_guard.record_cloud_publish_intent` returns when there is no
`CLOUD_EXECUTION_ID`). Phase 4 generalises it: every execution writes
`data/publish-intents/<execution_id>.json` (`O_EXCL`, fsync, directory fsync — the same mechanism)
before the irreversible click, and the cloud path keeps its existing directory and format. The
intent file is the outside-the-database witness that survives a database restore (§6.4).

**Uncertain publication stays exactly as today.** An expired lease in a final-click stage, or any
row with an intent marker and no confirmed outcome, becomes `uncertain`, never `pending`. Recovery
reads the same inputs as today: evidence, stage history, the intent marker, and whether the runner
subprocess is still alive.

**Deletes are guarded, not cascaded.** `ON DELETE RESTRICT` on posts and batches. Deletion goes
through the store, which ports today's guards: refuse while any execution is in flight
(`preparing`, `running`) or unresolved (`uncertain`, `needs_review`).

**Archive stays on disk.** `data/queue_archive/<YYYY-MM>.json` stays as it is: a read-only
history of old batches, not moved into the database. `archive_queue` becomes: (1) read the
finished batches from the database, (2) append them to the month file if not already there (by
`batch_id`) and fsync, (3) delete their rows in one transaction, through the guarded delete.
A crash between (2) and (3) repeats harmlessly, since (2) skips batches already archived.

### 4.7 Phone Manager tables (moved, unchanged)

`identities`, `observations`, `backups`, `restores`, `backup_folders` and `identity_imports` move
as they are. `observations.phone` and `backups.phone` keep the serial as recorded, plus a new
`device_id` column resolved through `device_aliases`. New links:

- `backups.identity_uid → identities.uid` (ON DELETE SET NULL)
- `backups.folder_id → backup_folders.id` (ON DELETE SET NULL)
- `restores.backup_id` stays plain TEXT (Hybrid backups live outside).

Credentials (`identities.password`, `identities.secret`) stay in this table only. See §9 for who
may read them.

### 4.8 Page Manager tables (moved, unchanged)

`pages`, `page_admins`, `page_followers` and `page_restores` move as they are. `page_admins.uid`
is not a foreign key.

**The Page overview logic stays in Python.** It includes accounts that work as a Page without an
admin row, uses live account health, and counts backups from Hybrid as well as local ones. A SQL
view is added only as an *input* (account and local-backup lookups by UID). It replaces nothing
until parity fixtures pass: inferred admins, one UID on several devices, held accounts, and
external backups.

### 4.9 Moved later

`reel_creator`, `websites` and `api-idempotency` move when someone next works on them.

### 4.10 Entity relationships

```
device_aliases *──1 devices 1───* accounts *───1 proxies ──replaced_by──► proxies
                                    │  │
                                    │  └── facebook_uid ··· identities.uid ··· page_admins.uid
                                    │                          │                    │
                                    │                       backups *──1 folders   pages
                                    │                          │
                                    │                       restores
                                    ├──* queue_executions *──1 queue_posts *──1 queue_batches
                                    │        └──1 queue_execution_logs
                                    ├──1 container_owners ──? queue_execution_id (optional FK from Phase 4)
                                    └── operations
  devices 1──1 phone_reservations (one holder per phone)
  ─── foreign key      ··· join without FK
```

---

## 5. Processes, entry points and packaging

### 5.1 Who touches what

| Component | Today | After |
|---|---|---|
| Backend + worker process (desktop sidecar, or the independently managed `anti-bot-worker` service) | writes JSON and SQLite | the **only** process that opens `app.sqlite3`, and only while holding `backend-service.lock` |
| Automation runners (`automation/tasks`, `automation/engine`) | read `config.json` | no database access; read a run context (§5.2); report through the loopback API |
| Docker launcher (`scripts/run_profile.sh`) | reads `config.json`, writes container status into it | reads the run context on stdin and returns status on stdout to the backend process that launched it; the backend saves status through the account store |
| Tauri setup (`main.rs`) | treats `data/manager_settings.json` + `proxies/proxy_pool.json` as "a data root"; discovers profiles by `profiles/*/config.json`; copies the data root on migration | treats a data root as valid if it has `data/app.sqlite3` **or** the legacy markers (upgrade path); discovers profiles through the backend API; data-root migration copies the database only with the backend stopped and after a WAL checkpoint, or with the SQLite backup API |
| `profile_transfer` (export/import ZIP) | `config.json` inside the ZIP | unchanged ZIP format, built from and written through `stores/accounts` (credentials handled as today) |
| Installers and release packaging | create empty JSON stores | create nothing; the backend creates and migrates the database at first start. Release secret scan and packaging exclude `app.sqlite3*`, `db-backups/`, `pre-db-backup-*/` |

### 5.2 Run context

`backend/run_context.py` builds, per launch, exactly what a runner or the launcher needs: the
environment, behaviour settings, container ports, and the proxy connection for that one account.
It never contains Facebook passwords or 2FA secrets. It is passed on stdin or written to a
0600 file under the profile folder that the runner deletes after reading. It is never read back
by the backend, so it can't become a second source of truth.

### 5.3 Install and attach scenarios

- **Fresh install:** no legacy files; the backend creates `app.sqlite3` with every domain marked
  `db` in the cutover table.
- **Upgrade:** legacy files present; cutover runs per domain (§6).
- **Independently managed worker:** whichever process holds `backend-service.lock` performs
  migrations and cutover. A desktop app that attaches to a running worker never migrates; it
  waits for the worker's `/api/health` to report the cutover state, and an old desktop build
  attaching to a newer database is refused with a clear message (schema version check).

---

## 6. Cutover, import and rollback

### 6.1 Per-domain cutover state

Domains, in their **fixed order**:

| Order | Domain | Contains | Depends on |
|---|---|---|---|
| 1 | `settings` | settings | — |
| 2 | `accounts` | devices, aliases, proxies, accounts, container owners, phone reservations, operations | settings |
| 3 | `queue` | batches, posts, executions, logs | accounts |
| 4 | `phone_library` | identities, observations, backups, restores, folders | accounts, devices |
| 5 | `page_library` | pages, admins, followers, Page restores | accounts, phone_library |

**Forward cutover goes in this order; rollback goes in exactly the reverse order.** A domain can
move to the database only when everything it depends on is already `db`, and can go back to legacy
only when everything that depends on it is already `legacy`. So a writable legacy account store
can never coexist with a live SQL queue whose foreign keys point at account rows. `cutover.py`
refuses any other order.

```sql
CREATE TABLE storage_cutover (
  domain       TEXT PRIMARY KEY,
  state        TEXT NOT NULL CHECK (state IN
                 ('legacy','importing','imported','retiring','db',
                  'exporting','exported','swapping')),
  generation   INTEGER NOT NULL DEFAULT 0,  -- increments on every forward or reverse move
  source_hash  TEXT,          -- JSON: hash of each legacy file as imported / as exported
  backup_path  TEXT,
  updated_at   REAL NOT NULL
);
```

**Which storage a domain uses is decided only by this table**, read at startup:

| State | Authoritative store | On restart |
|---|---|---|
| `legacy` | legacy files | — |
| `importing` | legacy files | delete the domain's rows, import again (§6.2 step 3) |
| `imported`, `retiring` | database | finish retiring (§6.2 step 4) |
| `db` | database | — |
| `exporting` | database | delete the staged export, then retry it or return to `db` |
| `exported` | database | staged files are complete and hashed; go on to `swapping` |
| `swapping` | **neither starts** until finished | finish moving staged files into place (§6.4.1), then `legacy` |

Exactly one generation is authoritative at every moment; the switch happens at one committed state
change. There is no setting a person can flip that lets both paths write.

### 6.2 Cutover procedure (one domain)

Runs at backend startup, holding `backend-service.lock`, before the API or the worker starts
taking work:

1. **Quiesce.** Refuse to start the cutover while any surviving runner or launcher subprocess
   (from container owner records and queue leases) is alive; wait for it to finish or be
   recovered through the normal paths. Its writes would go to the legacy store.
2. **Back up the sources.** JSON files are copied; SQLite sources (`library.sqlite3`,
   `pages.sqlite3`) are copied with the SQLite backup API, never as raw files. Everything goes to
   `data/pre-db-backup-<timestamp>/` (0700, files 0600). State → `importing`, with `backup_path`.
3. **Import** the domain's rows into `app.sqlite3` in **one transaction**, together with
   `state='imported'` and `source_hash`. A crash before the commit leaves `importing` and no
   rows; on restart the domain's rows are deleted and the import runs again.
4. **Retire the legacy files.** State → `retiring`; rename each file to `*.migrated`;
   state → `db`. On restart from `retiring`: for each legacy file still present, compare it with
   `source_hash`. Unchanged → rename it. Changed → stop and report; nothing should write it once
   the domain is `imported`, so a change means a writer was missed, which a person must look at.
5. **Domain live.** The rest of the app now uses the database for this domain.

**Building the first database file:** on first creation the database is built as
`app.sqlite3.new` in rollback-journal mode (`journal_mode=DELETE`), checked with
`PRAGMA integrity_check` and `PRAGMA foreign_key_check`, closed, `fsync`ed and renamed to
`app.sqlite3`; only then is it reopened and switched to WAL. A file is never renamed while it has
a live `-wal` sidecar. A test covers this, because renaming a WAL database with an open sidecar
gives a disk I/O error on the next open.

### 6.3 Import rules (aligned with the schema)

Every rule has a fixture in the importer tests.

| Conflict | Representation |
|---|---|
| proxy `profile_ids` ≠ account `network.proxy_id` | the account's `proxy_id` wins; logged |
| account copy of proxy host/port/user/pass ≠ pool | the pool wins; account keeps only `proxy_id` |
| account `proxy_id` not in pool | a new proxy from the account's copied details, `source_id='recovered'`, flagged |
| proxy over the cap | all current members kept (the cap applies only to new members), flagged |
| two active phone accounts with one UID on one phone | the older stays; the newer becomes `review`, with `source_snapshot` and `review_reason`, outside the unique indexes |
| two active accounts on one Android user | same: the newer becomes `review` |
| detached phone account with a cleared Android user | `status='detached'`, `android_user` NULL (allowed by the CHECK) |
| phone whose serials appear under several keys | one `devices` row, all serials in `device_aliases` |
| phone account whose phone isn't in `android_devices.json` | new device + alias from `runtime.device_serial` |
| queue execution / restore / owner naming a missing account | a `historical` account row (name and surface from the referencing record) so the foreign key holds; flagged |
| backup `identity_uid` / `folder_id` pointing nowhere | NULL, flagged |
| config or pool key not mapped to a column | kept in `extra`; round-trip test |
| `execution_id` missing or duplicated in the legacy queue | import refused for the queue domain and reported; never invented |

### 6.4 Rollback against current history

Renaming `*.migrated` files back, or restoring an old database backup, would bring back a
snapshot older than what the worker has already reported. So neither is the rollback path.

#### 6.4.1 Rolling a domain back (reverse cutover)

`python -m backend.db.legacy export <domain>`, backend stopped, `backend-service.lock` held,
quiesced as in §6.2 step 1, and only if every dependent domain is already `legacy` (§6.1):

1. State → `exporting`, `generation + 1`. The database stays authoritative.
2. Write the domain's **current** rows as staged files next to their targets, named
   `<target>.export-<generation>` (JSON stores, `config.json` per account, `queue_details/` from
   `queue_execution_logs`, and for the libraries a fresh `library.sqlite3` / `pages.sqlite3` built
   in rollback-journal mode and closed). Every staged file is fsynced, then its directory.
3. State → `exported` with the list of staged files and their hashes, in one transaction.
4. State → `swapping`. Rename each staged file over its target. On restart in `swapping`, a target
   whose hash already matches is skipped and a remaining staged file is renamed, so the step
   finishes no matter where it stopped. Nothing else starts while a domain is `swapping`.
5. State → `legacy`. The domain's database rows stay but are ignored until a future forward
   cutover, which re-imports from the legacy files.

A crash in `exporting` deletes the staged files on restart and leaves the database authoritative.
The old `*.migrated` archives are never renamed back.

#### 6.4.2 Restoring a database backup (corruption only)

A backup restore can rewind the queue while the worker journal, cloud tokens and publish intents
stay current. So restore runs `reconcile.py` before any dispatch:

1. Dispatch, new claims and the worker's outbound queue stay paused.
2. **Invalidate every local claim:** for every execution, set `lease_owner = NULL` and increment
   `lease_token`. Local runners started before the restore can no longer write. Cloud tokens
   (`cloud_lease_token`) are untouched; they come from the server and must survive unchanged.
3. For every execution, gather the witnesses that live **outside** the database and are newer
   than the backup: the worker journal (attempts, events, acknowledgements), publish-intent files
   (desktop and cloud, §4.6), publication evidence on disk, and container owner / runner processes
   still alive.
4. Apply them:
   - a publish intent or evidence after the backup → `uncertain`, never `pending`;
   - a journal final-click stage → `needs_review`;
   - unacknowledged cloud outcomes are replayed onto the row with their original attempt ID,
     sequence numbers and cloud token;
   - an execution in the journal but missing from the restore is recreated as `needs_review` with
     its original `execution_id`.
5. **Executions whose outcome can't be established stay paused.** Any execution that the restore
   put in a non-terminal state and that ran at any time after the backup was taken (its runner,
   owner, journal or evidence shows activity after the backup time) and has no conclusive witness
   becomes `needs_review`. It is never dispatched again automatically.
6. Dispatch resumes for everything else.

The desktop publish-intent file (Phase 4) is what makes step 4 safe for desktop-only
publications; until Phase 4 ships, a database restore marks every non-terminal execution active
after the backup as `needs_review`.

---

## 7. Phases

Each phase ships on its own and leaves the app working.

During Phase 1, `python -m backend.db.legacy export settings` rolls settings back while the
backend is stopped. `python -m backend.db.legacy import settings` explicitly re-enables the
database afterward. Startup honors a completed rollback and resumes an interrupted export
before serving requests.

For later domains, stop the desktop backend and any independent worker on the chosen data root.
Run `python -m backend.db.legacy import <domain>` in this order: `settings`, `accounts`,
`queue`, `phone_library`, `page_library`. Use `export <domain>` in reverse order to roll back
current data. Run these commands with the same `AUTOMAT_FB_ROOT` as the backend.

The corruption recovery command is `python -m backend.db.legacy restore <backup.sqlite3>`.
It validates the backup and storage generation before installation, keeps the original database
and sidecars for inspection, and holds restored runnable executions for review. The worker
journal stays in place so its original outbox messages can still be acknowledged.

### Phase 0: drift report
- `importer.py --dry-run`: reads all stores (read-only, no lock needed beyond reading), writes a
  **redacted** report (§9) to `data/db-migration-report.md` (0600, Git-ignored). It never calls a
  function that writes (no `save_posting_queue`, no housekeeping).
- The report includes the performance baseline (§10.5), measured on a **temporary copy** of the
  data, never on the live files.
- The inventory covers every store in §1.1, including `queue_archive/`, `phone_reservations.json`,
  `maintenance_jobs.json` and the publish-intent folder.
- **Exit:** report run on real data and reviewed; §6.3 rules confirmed or adjusted.

### Phase 1: database core, cutover, security, settings
- `core.py` (savepoints, isolated listeners, FULL sync), `migrate.py`, `cutover.py`, `backup.py`.
- `.gitignore` and release packaging exclusions (§9); file permissions at creation.
- Move `manager_settings.json`, `pc_identity.json`, `phone_manager.json` into `settings`.
- Tauri setup accepts `app.sqlite3` or the legacy markers.
- **Exit:** crash-point tests for the settings cutover pass (kill at each step, restart, resumes);
  fresh install, upgrade and attach-to-worker start cleanly.

### Phase 2: account store over JSON
- `stores/accounts.py` over `config.json`; all 35 Python readers moved onto it.
- `run_context.py`; runners and `run_profile.sh` switched to the run context; the backend saves
  launcher status through the account store after consuming the child process output.
- Tauri profile discovery through the API.
- Guard test for `config.json` (Python, shell, Rust).
- **Exit:** guard test passes; no stored data changed.

### Phase 3: accounts, devices, proxies, containers into the database
- Tables §4.2–4.5 and `operations` (§3.7). Cutover of the `accounts` domain.
- Proxy users moved onto `stores/proxies`; `profile_ids` and `network.proxy_*` replaced.
- Webshare replace and proxy move rebuilt on `operations` (per-account sub-entries).
- Container ownership state machine moved with token-checked transitions, `operation_id` separate
  from the optional queue reference (§4.5).
- Phone reservations and maintenance jobs move into the database (§3.7.1); the maintenance start
  handshake and root rule kept (§3.7.2).
- Preserve the identity-sharing proxy exception (§4.3). Run the existing tests named in §8
  through the phone import entry point with the SQLite stores active.
- **Exit:** proxy, phone, email update, Page create and container lifecycle tests pass, including
  the existing identity-sharing tests and a crash during Docker stop; device alias merge fixtures
  pass; drift report on the new database is empty.

### Phase 4: queue
- Tables §4.6 and `queue_details/` import. Cutover of the `queue` domain.
- Admission ported from `queue_scheduler` with its existing tests; fencing on every executor write;
  delete guards ported.
- `container_owners` rebuilt with the `queue_execution_id` foreign key.
- Lease revocation on every lease end; local token separate from the cloud token (§4.6).
- Publish-intent files for desktop executions too (§4.6).
- `archive_queue` reads from the database; `data/queue_archive/` stays on disk (§4.6).
- Logs buffered into `queue_execution_logs` (§10.3).
- **Exit:** queue, scheduler, safety, worker and recovery tests pass, plus the new crash tests
  (§8); the concurrency benchmark (§10.5) passes and is compared with the Phase 0 baseline.

### Phase 5: Phone Manager and Page Manager libraries
- Cutover of `phone_library` and `page_library`; device IDs resolved for observations and backups.
- Phone restore and backup rebuilt on `operations`, keeping the root check and reservations.
- Page overview stays in Python; the SQL input view is added behind parity fixtures.
- **Exit:** Phone Manager and Page Manager tests and parity fixtures pass.

### Phase 6: live UI and cleanup
- Event stream (§3.8) with the gateway exclusion; panels move off polling one at a time.
- Remove legacy code paths for domains in `db`. Delete `*.migrated` and `pre-db-backup-*`
  folders one release after the last cutover, only for domains in `db`.
- **Status:** Queue, Accounts, Mini status, account stages, the batch creator, Phone Manager
  backups and Pages reload on change events and poll only while the stream is down. Account
  stages still refresh every five minutes on a live stream because they also change with the
  clock. Polling stays where the data is not in the database: container state from Docker, ADB
  state, and progress of running jobs, restores and exports. The legacy cleanup waits for the
  release after the December 21, 2026 cutover, because rollback (`export <domain>`) depends on it.

| Phase | Size | Value |
|---|---|---|
| 0 Drift report | S | measures the real problem |
| 1 Core, cutover, security, settings | M | foundation, proven on the smallest domain |
| 2 Account store over JSON, run context, launcher | **L** | most of the work, no data risk |
| 3 Accounts/devices/proxies/containers | L | removes most drift |
| 4 Queue | L | atomic admission, fencing everywhere |
| 5 Libraries | M | real links; restore on operations |
| 6 Events + cleanup | S | UI always agrees with itself |

---

## 8. Tests and guard rails

**Guards**
- No direct legacy access: scans Python, `scripts/*.sh` and `manager-app/src-tauri` for the
  legacy file names outside `backend/db/` and `backend/stores/` (allow-list for `importer.py`,
  `legacy.py` and Tauri's legacy-marker check).
- No foreign SQL: a module's SQL may name only its own tables.
- No database access outside the writer process.
- `synchronous=FULL`, `foreign_keys=ON` and WAL asserted on startup.

**Core**
- A nested store call that raises leaves no writes even when the caller catches the exception.
- A listener that raises doesn't affect the commit, the caller or other listeners.
- No event after a rollback.

**Cutover**
- Kill at every step of §6.2 for each domain, restart, verify it resumes to the same end state.
- Legacy file changed after `imported` → cutover stops and reports.
- WAL rename hazard: the candidate is never renamed with a live sidecar; reopening works.
- Fresh install, upgrade, and desktop attaching to an independently managed worker.

**Import fixtures** (one per §6.3 row), plus a JSON → DB → JSON round trip with no lost keys.

**Accounts and devices**
- USB and wireless serials of one phone resolve to one device; duplicates across them are caught.
- UID set once; Android user binding fixed except detach; `bind_uid` refuses a changed user serial.
- The per-phone UID index doesn't apply to PC accounts.

**Proxies**
- Existing holder stays after the cap is lowered; a new ordinary assignment is refused.
- Cap counts PC and phone alike; deleted and historical rows never count.
- Central lease, `lease_ended`, `held_by_phone` and retired proxies refused as today.
- Duplicate active endpoint with empty username refused.
- `profile_ids` response unchanged.
- Keep the existing tests in `backend/tests/test_android_devices.py` and run them against SQLite
  in Phase 3. Preserve their assertions if the fixtures need to switch storage backends.
  - `test_an_identity_already_an_account_elsewhere_asks_for_the_same_proxy` covers confirmation,
    refusal of other proxies, and both accounts appearing in `profile_ids` even at the default cap of 1.
  - `test_an_identity_already_an_account_on_the_same_phone_is_never_shared` covers refusal on the
    same phone even with confirmation.

**Queue**
- Crash before the publish intent is saved → execution recovers as today (retryable).
- Crash after the intent is saved → `uncertain`, never `pending`.
- A stale result arriving after a newer claim is dropped (fencing), for heartbeat, progress,
  evidence, completion and cleanup.
- Deleting a batch or post with in-flight or unresolved executions is refused.
- Admission parity: the existing scheduler test suite runs unchanged against the SQL store.

**Queue fencing (revision 3)**
- A stale write right after each kind of revocation — release, completion, recovery to
  `uncertain`, expiry, cancellation — is rejected before any new claim.
- A write from the right token but the wrong owner, or in a state not allowed for that mutation,
  is rejected.
- Cloud lease tokens are stored and returned byte for byte across a reconnect.
- A desktop execution writes its publish-intent file before the final click; a second intent for
  the same execution fails (`O_EXCL`).

**Rollback**
- Export a domain back to legacy after changes → legacy files hold the current rows.
- Kill at every step of the reverse cutover (`exporting`, `exported`, `swapping`), restart →
  exactly one complete generation is authoritative and the export finishes or is discarded.
- Rolling back `accounts` while `queue` is `db` is refused; so is moving `queue` forward while
  `accounts` is `legacy`.
- Restore a database backup with an unacknowledged cloud outcome in the journal → the outcome is
  replayed with its original cloud token, all local claims are invalidated, no execution goes back
  to `pending`, dispatch waits.
- Restore a backup older than a desktop publication → the intent file makes it `uncertain`; with no
  witness but activity after the backup → `needs_review`, never dispatched.

**Containers and phones (revision 3)**
- Manual automation, standalone Live and profile export acquire ownership with no queue
  execution, before and after the Phase 4 foreign key.
- Expiry triggers on whichever of heartbeat and hard deadline comes first; `used = 0` release
  stops nothing; a live other manager is left alone.
- Crash at each step of the maintenance start handshake → the worker never touches the phone
  without `start`; reservation and operation stay consistent.
- Detach an account, then try to bind it to another Android user or make it active → refused;
  the same UID on the new user works only as a new account.
- Identity-sharing import above the cap still works on the owner's proxy only, and never on two
  users of one phone.

**Events (revision 3)**
- A commit during reconnect (between subscribe and snapshot) is not missed.
- A proxy change reloads every panel that renders proxy data (Proxy Panel and Phone Manager).

**External operations**
- Restore completes on the phone, then the backend dies → on restart the restore settles without
  repeating it; a review-needed restore keeps the phone reserved.
- Webshare replacement with some account moves done → restart settles those and keeps the rest
  pending.
- ADB root on → the operation waits, does not fail.

**Events**
- Streaming fetch with `X-Manager-Token`; request without the token refused.
- The web gateway refuses `/api/events`.
- After reconnect, the panel reloads before applying events.

**Performance**
- Concurrency benchmark (§10.5): 20 executors plus readers, no lock errors, p99 write < 50 ms.
- No store call directly inside an `async def` route.
- A crash during buffered logging loses only logs, never status, intent markers or evidence.

**Security**
- Database, sidecars, staging file, backup folders and report are 0600/0700 from creation.
- Report contains no passwords, 2FA secrets, proxy passwords or cookies.
- Git ignore and release packaging exclude every artifact in §9.

---

## 9. Credentials and private artifacts

Files that can hold credentials (identity passwords and 2FA secrets, proxy passwords):

| Artifact | Protection |
|---|---|
| `data/app.sqlite3`, `-wal`, `-shm`, `app.sqlite3.new` | created under umask 077 (0600) |
| `data/db-backups/` | 0700, files 0600 |
| `data/pre-db-backup-*/` | 0700, files 0600 |
| `data/db-migration-report.md` | 0600; credentials redacted (values replaced with "set"/"empty") |
| run context files | 0600, no Facebook credentials, deleted after read |

`.gitignore` gains `data/app.sqlite3*`, `data/db-backups/`, `data/pre-db-backup-*/`,
`data/db-migration-report.md`, `profiles/*/run_context*.json`. The release secret scan and
packaging exclude the same paths. Profile export and any support bundle never include them.

**Who can read credentials:** in normal operation, only the backend process, and inside it only
the identity store's functions that already handle credentials. Runners and the launcher get no
database access (§5.1) and receive only the run context, so they don't depend on or touch
credentials.

**What this does not protect against:** runners run as the same OS user as the backend, and that
user can read its own 0600 files, including the database. So the design keeps credentials out of
runners' normal path; it is **not** a boundary against a compromised runner. That is the same as
today (runners can read `profiles/*/config.json` and the libraries now) and is out of scope here.
If it becomes a requirement, it needs an OS-enforced boundary — runners under a separate OS user,
or in a container without the data folder mounted — which would be its own plan.

---

## 10. Performance and parallelism

### 10.1 Where time is lost today

- **Queue:** every stage change, evidence write and completion
  (`persist_queue_execution_stage`, `persist_queue_execution_evidence`,
  `complete_queue_preparation`) takes the global `with_queue_claim_lock`, reads the whole
  `posting_queue.json`, rotates a backup copy and rewrites the whole file. All running accounts
  wait for each other on that one lock, and each wait costs a full-file rewrite.
- **Accounts:** listing accounts opens and parses every `profiles/*/config.json`; 35 files each
  do their own parsing.
- **Cross-store pages:** Phone Manager and Page Manager join accounts, devices, backups and
  Pages in Python, one lookup at a time.

### 10.2 What the database changes

| Today | With the database |
|---|---|
| A stage change rewrites the whole queue file | one-row `UPDATE`, about 1 ms |
| One global lock for the whole queue | the write lock is held only for that short update |
| Readers wait for writers | WAL: reads never wait for writes |
| Listing accounts parses N files | one indexed query |
| Phone/Page Manager join in Python | one SQL join |

Even with `synchronous=FULL` (a disk flush per commit), SQLite sustains hundreds of commits per
second. At its busiest the app needs tens. The database is not the bottleneck; transactions held
too long would be, and §3.3 already forbids slow work inside them.

### 10.3 Rules for staying fast

1. **Short transactions only.** No ADB, Docker, network calls or sleeps inside `transaction()`;
   external work follows §3.7.
2. **Logs apart from status.** Logs and telemetry go to `queue_execution_logs`, buffered in
   memory per execution and flushed every few seconds and at the end of each stage. The status
   row stays small, so status updates stay fast. A crash loses at most the last few seconds of
   *logs*, never status, intent markers or evidence, which are written immediately.
3. **Heartbeats saved sparingly.** Only lease and heartbeat expiry timestamps are written, at
   the existing intervals (container heartbeat every 90 s). Live progress shown in the UI can
   travel as an event without being saved each time.
4. **One connection per thread** in the writer process. A dedicated writer thread with a queue
   is added only if measurements (§10.5) show lock waits.
5. **No blocking in async routes.** Any `async def` route (53 of 289 today) that touches the
   database calls the store through the threadpool (`run_in_threadpool`), so it never blocks
   other requests. A guard test flags store calls made directly inside `async def` routes.
6. **List queries, not loops.** Pages that show accounts with their proxy, phone and backups load
   in one query; no N+1 lookups.
7. **Indexes for the hot queries:** executions by status, an account's executions, accounts by
   proxy, by phone user and by UID, open operations (all in §4).
8. **Paged history.** Finished executions and logs are read page by page, never loaded whole, so
   a long history doesn't slow the queue screen.

### 10.4 Parallel work

The database stops serialising work that was already parallel. It doesn't decide how much runs
at once:

- **Admission sets the limit.** Today `max_publishers = 2` and `max_preparers = 2`
  (`queue_scheduler.py`), plus CPU/RAM admission for containers. Once claiming is one atomic
  statement with a fencing token (§4.6), raising these is a decision about CPU, RAM and account
  risk, no longer about data safety. This plan doesn't change the limits; it makes them safe to
  change.
- **One lane per phone.** A phone runs one job at a time (one Android user active), but phones
  run alongside each other. Lanes come from the existing phone reservation, now a row, not a
  file lock.
- **PC containers** run in parallel up to the resource admission limit.
- **Desktop and cloud work claim from the same store.** Two claims can't take the same
  execution, and a stale claimer can't write (fencing), so several scheduler loops are safe.

### 10.5 Measuring

- `core.py` logs any transaction longer than 50 ms and any wait for the write lock over 100 ms,
  with the calling store function.
- **Phase 0 baseline:** the data folder is copied (SQLite files with the backup API) to a
  temporary directory, and today's `save_posting_queue` and account listing are timed against
  that copy with the paths pointed at it. The live data is only read. The numbers go into the
  report and the copy is deleted.
- **Benchmark test:** 20 simulated executors change stages, write evidence and heartbeat
  concurrently for 60 s, with readers listing the queue. Pass: no "database is locked" errors,
  99th-percentile write under 50 ms, reads never wait on writes.
- Run `python -m backend.db.queue_benchmark` for the original workload and add
  `--changing-values` to force a new durable update on every simulated write. Both runs use a
  temporary synthetic database and leave the runtime data alone.
- After Phase 4, the same timings are taken again and compared with the Phase 0 baseline.

---

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Both storage paths writable after a crash | storage path chosen only by `storage_cutover`; source hash check on resume (§6) |
| Rollback loses reported history | export current rows, never restore old snapshots without reconcile (§6.4) |
| Desktop or launcher still reads JSON | Phase 2 moves them; guard test covers shell and Rust |
| Stale executor writes after its lease ends | token increments and owner clears on every lease end; writes check token, owner and state (§4.6) |
| Restore rewinds a publication | publish-intent files for every execution; unknown outcomes stay paused (§6.4.2) |
| Rollback leaves the queue pointing at stale accounts | fixed domain order; reverse-only rollback (§6.1) |
| Admission behaviour changes | admission logic ported unchanged; existing tests run against the new store |
| One phone split into two devices | stable device ID with unique aliases (§4.2) |
| External change done but database rolled back | operations: intent → outcome → retryable settlement (§3.7) |
| Slow work holds the write lock | rule: no external calls inside transactions |
| Power loss loses a recent commit | `synchronous=FULL` |
| Database writes become a bottleneck | short transactions, logs buffered apart from status, slow-transaction logging, benchmark (§10) |
| Async routes block on the database | store calls go through the threadpool; guard test |
| Credentials leak through artifacts | §9 permissions, redaction, exclusions; runners get no DB access in normal operation (not a boundary against a compromised same-user runner) |
| Unrelated working-tree edits | each phase is its own change; unrelated edits left alone |

---

## 12. Review responses

### Revision 3 (second review)

| # | Review point | Decision | Where |
|---|---|---|---|
| 1 | Revoke write authority when a lease ends | accepted: token increments and owner clears on every lease end; writes check token, owner and state | §4.6 |
| 2 | Local fencing vs cloud tokens; desktop publications on restore | accepted: separate `cloud_lease_token` kept verbatim; restore invalidates local claims; desktop publish intents; unknown outcomes stay paused | §4.6, §6.4.2 |
| 3 | Resumable reverse cutover; rollback dependencies | accepted: staged export with `exporting/exported/swapping`; fixed forward order and reverse-only rollback | §6.1, §6.4.1 |
| 4 | Non-queue container owners; `manager_id`, `used`; either deadline | accepted: `operation_id` + optional `queue_execution_id`; fields and expiry rule kept | §4.5 |
| 5 | Reservations across database and filesystem; maintenance handshake; root backup | accepted: reservations and maintenance jobs move into the database in Phase 3; handshake and root rule kept step by step | §3.7.1, §3.7.2 |
| 6 | Detached account reattached to another user | accepted: detachment is terminal (trigger) | §4.4 |
| P2 | Phase 0 read-only; `queue_archive` | accepted: benchmark on a temporary copy; archive stays on disk | Phase 0, §4.6, §10.5 |
| P2 | Proxy-cap identity-sharing exception | **declined**: the exception is a deliberate, tested feature. `AGENTS.md` documents the conditions, and Phase 3 requires the existing tests to pass against SQLite. | §4.3, Phase 3, §8 |
| P2 | Runner credential boundary | accepted as a wording fix: the run context is not a security boundary against a same-user runner; an OS boundary is out of scope | §9 |
| P2 | Event reconnect race | accepted: subscribe first, commit `seq`, reload if newer | §3.8 |

### Revision 2 (first review)

| # | Review point | Where answered |
|---|---|---|
| 1 | Resumable per-domain cutover, data-root lock, subprocesses, SQLite-aware backups, WAL rename | §6.1, §6.2 |
| 2 | Rollback against current execution history | §6.4 |
| 3 | Tauri setup, data-root migration, launcher, installers, packaging | §5, Phases 1–2, §8 |
| 4 | Preserve `execution_id`, admission, fencing on all writes | §4.6 |
| 5 | Publication evidence, unresolved rows, `queue_details`, delete guards, crash tests | §4.6, §8 |
| 6 | Container ownership state machine; Phase 3 vs queue in JSON | §4.5 |
| 7 | Import rules that fit the schema; phone-only UID index | §4.4, §6.3 |
| 8 | Stable device IDs with aliases; UID and Android user set once; serial check | §4.2, §4.4 |
| 9 | Recovery after external operations; reservations; ADB root rule | §3.7 |
| 10 | Proxy cap behaviour, metadata, NULL username, `profile_ids` response | §4.3 |
| 11 | Savepoints, listener isolation, WAL and read-only access, durability policy | §3.3, §5.1 |
| 12 | Page Manager parity before using a view | §4.8 |
| 13 | Credential artifacts, Git, exports, runner access | §9 |
| 14 | Event authentication, gateway exclusion, reconnect, multi-topic panels | §3.8 |
