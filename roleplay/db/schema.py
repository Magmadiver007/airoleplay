"""SQLite schema and connection helper."""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    settings    TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS characters (
    id           INTEGER PRIMARY KEY,
    campaign_id  INTEGER NOT NULL REFERENCES campaigns(id),
    name         TEXT NOT NULL,
    bio          TEXT NOT NULL DEFAULT '',
    personality  TEXT NOT NULL DEFAULT '',
    speech_style TEXT NOT NULL DEFAULT '',
    goals        TEXT NOT NULL DEFAULT '',
    secrets      TEXT NOT NULL DEFAULT '',
    is_human     INTEGER NOT NULL DEFAULT 0,
    active       INTEGER NOT NULL DEFAULT 1,
    UNIQUE (campaign_id, name)
);

CREATE TABLE IF NOT EXISTS character_state (
    character_id INTEGER PRIMARY KEY REFERENCES characters(id),
    mood         TEXT NOT NULL DEFAULT '',
    current_goal TEXT NOT NULL DEFAULT '',
    location     TEXT NOT NULL DEFAULT '',
    ap           INTEGER NOT NULL DEFAULT 0,
    ended        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS relationships (
    id          INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    from_id     INTEGER NOT NULL REFERENCES characters(id),
    to_id       INTEGER NOT NULL REFERENCES characters(id),
    trust       INTEGER NOT NULL DEFAULT 0,
    affinity    INTEGER NOT NULL DEFAULT 0,
    reason      TEXT NOT NULL DEFAULT '',
    UNIQUE (from_id, to_id)
);

CREATE TABLE IF NOT EXISTS rounds (
    id                INTEGER PRIMARY KEY,
    campaign_id       INTEGER NOT NULL REFERENCES campaigns(id),
    number            INTEGER NOT NULL,
    status            TEXT NOT NULL DEFAULT 'narrative'
                      CHECK (status IN ('narrative','action','paused','done')),
    narration_post_id INTEGER,
    started_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at       TEXT,
    UNIQUE (campaign_id, number)
);

CREATE TABLE IF NOT EXISTS actions (
    id           INTEGER PRIMARY KEY,
    round_id     INTEGER NOT NULL REFERENCES rounds(id),
    character_id INTEGER NOT NULL REFERENCES characters(id),
    operation_id TEXT NOT NULL UNIQUE,
    action_type  TEXT NOT NULL,
    target       TEXT NOT NULL DEFAULT '',
    intent       TEXT NOT NULL DEFAULT '',
    post         TEXT NOT NULL DEFAULT '',
    ap_cost      INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL
                 CHECK (status IN ('accepted','rejected','pending_gm','resolved')),
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS posts (
    id          INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    round_id    INTEGER REFERENCES rounds(id),
    author_id   INTEGER REFERENCES characters(id),   -- NULL = game master
    kind        TEXT NOT NULL CHECK (kind IN ('gm','character')),
    body        TEXT NOT NULL,
    action_id   INTEGER REFERENCES actions(id),
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Immutable log of objective facts.
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    round_id    INTEGER REFERENCES rounds(id),
    type        TEXT NOT NULL,
    payload     TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are immutable'); END;

CREATE TABLE IF NOT EXISTS character_memory (
    id           INTEGER PRIMARY KEY,
    character_id INTEGER NOT NULL REFERENCES characters(id),
    event_id     INTEGER REFERENCES events(id),
    kind         TEXT NOT NULL DEFAULT 'memory' CHECK (kind IN ('memory','interpretation')),
    content      TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS knowledge (
    id           INTEGER PRIMARY KEY,
    character_id INTEGER NOT NULL REFERENCES characters(id),
    event_id     INTEGER REFERENCES events(id),
    fact         TEXT NOT NULL,
    UNIQUE (character_id, event_id)
);

CREATE TABLE IF NOT EXISTS world_state (
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    PRIMARY KEY (campaign_id, key)
);

CREATE TABLE IF NOT EXISTS summaries (
    id          INTEGER PRIMARY KEY,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    from_round  INTEGER NOT NULL,
    to_round    INTEGER NOT NULL,
    body        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_requests (
    id            INTEGER PRIMARY KEY,
    campaign_id   INTEGER REFERENCES campaigns(id),
    round_id      INTEGER REFERENCES rounds(id),
    operation_id  TEXT NOT NULL,
    role          TEXT NOT NULL,
    character_id  INTEGER REFERENCES characters(id),
    provider      TEXT NOT NULL,
    model         TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost          REAL NOT NULL DEFAULT 0,
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL CHECK (status IN ('ok','error')),
    response      TEXT,
    error         TEXT,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
-- A successful operation is stored once; failed attempts may repeat.
CREATE UNIQUE INDEX IF NOT EXISTS llm_requests_ok_op
    ON llm_requests(operation_id) WHERE status = 'ok';
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    init_schema(conn)
    return conn
