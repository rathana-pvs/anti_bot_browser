CREATE TABLE queue_metadata (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);

CREATE TABLE queue_batches (
  id TEXT PRIMARY KEY, position INTEGER NOT NULL, day TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
);

CREATE TABLE queue_posts (
  id         TEXT PRIMARY KEY,
  legacy_post_id TEXT NOT NULL,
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
  position        INTEGER NOT NULL,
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
CREATE INDEX queue_posts_batch ON queue_posts(batch_id,position);
