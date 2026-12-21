CREATE TABLE devices (
  id          TEXT PRIMARY KEY,                    -- 'pc', or 'phone-<uuid>' assigned once
  kind        TEXT NOT NULL CHECK (kind IN ('pc','phone')),
  label       TEXT,
  hardware_id TEXT,                                -- stable hardware serial when ADB reports one
  settings    TEXT NOT NULL DEFAULT '{}',          -- JSON: auto_warming, active_hours, …
  merged_into TEXT REFERENCES devices(id),         -- set when two rows turn out to be one phone
  first_seen  REAL, last_seen REAL,
  CHECK ((id = 'pc' AND kind = 'pc') OR (id <> 'pc' AND kind = 'phone'))
);
CREATE UNIQUE INDEX devices_hardware ON devices(hardware_id) WHERE hardware_id IS NOT NULL;

CREATE TABLE device_aliases (
  alias      TEXT PRIMARY KEY,                     -- an ADB serial (USB or ip:port); unique
  device_id  TEXT NOT NULL REFERENCES devices(id),
  first_seen REAL NOT NULL, last_seen REAL NOT NULL
);

INSERT INTO devices (id, kind, label) VALUES ('pc', 'pc', 'This PC');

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
         AND (android_user IS NOT NULL OR status IN ('detached','historical','review','deleted')))
);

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

CREATE TRIGGER accounts_archive_terminal BEFORE UPDATE OF status ON accounts
WHEN OLD.status IN ('historical','deleted') AND NEW.status NOT IN ('historical','deleted')
BEGIN SELECT RAISE(ABORT, 'An archived account stays archived; create a new account.'); END;

-- Which accounts count toward a proxy's cap. One definition, used by assign() and the view.
CREATE VIEW proxy_members AS
  SELECT proxy_id, profile_id, surface FROM accounts
  WHERE proxy_id IS NOT NULL AND status NOT IN ('deleted','historical');

CREATE VIEW proxy_usage AS                           -- also builds the `profile_ids` response
  SELECT p.id AS proxy_id, COUNT(m.profile_id) AS used,
         COALESCE(json_group_array(m.profile_id) FILTER (WHERE m.profile_id IS NOT NULL), '[]') AS profile_ids
  FROM proxies p LEFT JOIN proxy_members m ON m.proxy_id = p.id GROUP BY p.id;

CREATE TABLE container_owners (
  profile_id           TEXT PRIMARY KEY REFERENCES accounts(profile_id),
  state                TEXT NOT NULL,              -- the existing states, unchanged (e.g. stopping,
                                                   --   cleanup_failed, handoff states)
  token                TEXT NOT NULL,              -- ownership token; changes on every new owner
  operation_id         TEXT NOT NULL,              -- whatever owns it: a queue execution id, a manual
                                                   --   automation id, a standalone Live id, a profile
                                                   --   export id — the value stored as execution_id today
  operation_kind       TEXT NOT NULL,              -- queue | manual | live | export | …
  queue_execution_id   TEXT,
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

CREATE TABLE phone_reservations (
  device_id       TEXT PRIMARY KEY REFERENCES devices(id),   -- one holder per physical phone
  holder          TEXT NOT NULL,                             -- job / execution holder id
  profile_id      TEXT REFERENCES accounts(profile_id),
  recovery        TEXT NOT NULL CHECK (recovery IN ('auto','review')),
  state           TEXT NOT NULL CHECK (state IN ('active','interrupted')),
  run_id          TEXT,
  interrupted_at  REAL,
  attempt_id      TEXT,
  process_pid     INTEGER,
  process_started REAL,                                      -- guards against pid reuse
  acquired_at     REAL NOT NULL,
  updated_at      REAL NOT NULL
);
