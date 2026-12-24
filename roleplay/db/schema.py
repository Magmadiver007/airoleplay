"""SQLite schema and connection helper."""
from __future__ import annotations

import sqlite3
from pathlib import Path

# Version 1 is SCHEMA below; every later version is a migration applied in order.
MIGRATIONS: dict[int, str] = {
    2: """
    ALTER TABLE llm_requests ADD COLUMN cost_known INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE posts ADD COLUMN visibility TEXT NOT NULL DEFAULT 'public';
    CREATE TABLE post_viewers (
        post_id      INTEGER NOT NULL REFERENCES posts(id),
        character_id INTEGER NOT NULL REFERENCES characters(id),
        PRIMARY KEY (post_id, character_id)
    );
    CREATE TABLE conflicts (
        id                  INTEGER PRIMARY KEY,
        round_id            INTEGER NOT NULL REFERENCES rounds(id),
        kind                TEXT NOT NULL,
        target              TEXT NOT NULL,
        winner_character_id INTEGER REFERENCES characters(id),
        created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE conflict_entries (
        conflict_id  INTEGER NOT NULL REFERENCES conflicts(id),
        character_id INTEGER NOT NULL REFERENCES characters(id),
        action_id    INTEGER NOT NULL REFERENCES actions(id),
        roll         INTEGER NOT NULL,
        modifier     INTEGER NOT NULL DEFAULT 0,
        rolls        TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (conflict_id, character_id)
    );
    """,
    3: """
    ALTER TABLE posts ADD COLUMN is_chapter INTEGER NOT NULL DEFAULT 0;
    """,
    4: """
    CREATE TABLE npcs (
        id           INTEGER PRIMARY KEY,
        campaign_id  INTEGER NOT NULL REFERENCES campaigns(id),
        name         TEXT NOT NULL,
        aliases      TEXT NOT NULL DEFAULT '',
        role         TEXT NOT NULL DEFAULT '',
        description  TEXT NOT NULL DEFAULT '',
        personality  TEXT NOT NULL DEFAULT '',
        speech_style TEXT NOT NULL DEFAULT '',
        backstory    TEXT NOT NULL DEFAULT '',
        goals        TEXT NOT NULL DEFAULT '',
        secrets      TEXT NOT NULL DEFAULT '',
        location     TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL DEFAULT 'active',
        UNIQUE (campaign_id, name)
    );
    """,
    5: """
    CREATE TABLE facts (
        id          INTEGER PRIMARY KEY,
        campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
        round_id    INTEGER REFERENCES rounds(id),
        kind        TEXT NOT NULL CHECK (kind IN ('established', 'change')),
        text        TEXT NOT NULL,
        created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE clocks (
        id              INTEGER PRIMARY KEY,
        campaign_id     INTEGER NOT NULL REFERENCES campaigns(id),
        name            TEXT NOT NULL,
        description     TEXT NOT NULL DEFAULT '',
        consequence     TEXT NOT NULL DEFAULT '',
        rounds_left     INTEGER NOT NULL,
        status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'fired', 'stopped')),
        created_round   INTEGER NOT NULL DEFAULT 0,
        last_tick_round INTEGER NOT NULL DEFAULT 0,
        fired_round     INTEGER NOT NULL DEFAULT 0,
        UNIQUE (campaign_id, name)
    );
    """,
}
SCHEMA_VERSION = max([1, *MIGRATIONS])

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


def _apply_migration(conn: sqlite3.Connection, version: int) -> None:
    try:
        # one transaction: the schema change and the version bump succeed or fail together
        conn.executescript(f"BEGIN;\n{MIGRATIONS[version]}\nPRAGMA user_version = {version};\nCOMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def init_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema version {version} is newer than this program supports ({SCHEMA_VERSION})"
        )
    if version == 0:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        version = 1
    for v in range(version + 1, SCHEMA_VERSION + 1):
        _apply_migration(conn, v)


def connect(path: str = ":memory:") -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)   # e.g. /data/ or campaigns/
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    init_schema(conn)
    return conn
