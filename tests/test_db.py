import sqlite3

import pytest

from roleplay.db import connect, repo
from tests.conftest import make_campaign


def test_campaign_defaults_and_overrides(conn):
    cid = repo.create_campaign(conn, "K", {"ap_per_round": 6})
    s = repo.get_campaign(conn, cid)["settings"]
    assert s["ap_per_round"] == 6 and s["free_talk_limit"] == 3


def test_character_gets_state_row(conn):
    cid, (a, _) = make_campaign(conn)
    assert repo.get_state(conn, a)["ap"] == 0
    assert [c["name"] for c in repo.list_characters(conn, cid)] == ["Ана", "Борис"]


def test_events_are_immutable(conn):
    cid, _ = make_campaign(conn)
    with conn:
        eid = repo.add_event(conn, cid, None, "x", {"a": 1})
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE events SET type = 'y' WHERE id = ?", (eid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM events WHERE id = ?", (eid,))


def test_state_survives_reopen(tmp_path):
    path = str(tmp_path / "game.db")
    c1 = connect(path)
    cid, (a, _) = make_campaign(c1)
    c1.close()
    c2 = connect(path)
    assert repo.get_campaign(c2, cid)["name"] == "Тест"
    assert repo.get_character(c2, a)["name"] == "Ана"


def test_llm_ok_operation_is_unique_but_errors_may_repeat(conn):
    ins = ("INSERT INTO llm_requests(operation_id, role, provider, model, status)"
           " VALUES ('op', 'r', 'p', 'm', ?)")
    conn.execute(ins, ("error",))
    conn.execute(ins, ("error",))
    conn.execute(ins, ("ok",))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(ins, ("ok",))


# ---- migrations -----------------------------------------------------------------
def _v1_database(path):
    from roleplay.db.schema import SCHEMA
    raw = sqlite3.connect(path)
    raw.executescript(SCHEMA)
    raw.execute("PRAGMA user_version = 1")
    raw.execute("INSERT INTO campaigns(id, name, settings) VALUES (1, 'Старая', '{\"ap_per_round\": 4}')")
    raw.execute("INSERT INTO characters(id, campaign_id, name) VALUES (1, 1, 'Ана')")
    raw.execute("INSERT INTO posts(id, campaign_id, kind, body) VALUES (1, 1, 'gm', 'Старый пост')")
    raw.execute("INSERT INTO llm_requests(operation_id, role, provider, model, status, cost)"
                " VALUES ('old', 'r', 'p', 'm', 'ok', 0.5)")
    raw.commit()
    raw.close()


def test_old_database_is_migrated_without_losing_data(tmp_path):
    path = str(tmp_path / "old.db")
    _v1_database(path)
    c = connect(path)
    from roleplay.db.schema import SCHEMA_VERSION
    assert c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert c.execute("SELECT body, visibility, is_chapter FROM posts").fetchone()[:] == ("Старый пост", "public", 0)
    assert c.execute("SELECT cost, cost_known FROM llm_requests").fetchone()[:] == (0.5, 1)
    assert repo.get_character(c, 1)["name"] == "Ана"
    c.execute("SELECT * FROM conflicts"), c.execute("SELECT * FROM post_viewers")   # new tables exist
    c.close()
    assert connect(path).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION   # idempotent


def test_new_database_gets_latest_version(conn):
    from roleplay.db.schema import SCHEMA_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION >= 3


def test_database_from_the_future_is_refused(tmp_path):
    path = str(tmp_path / "future.db")
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 99")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="newer"):
        connect(path)


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    from roleplay.db import schema
    path = str(tmp_path / "broken.db")
    _v1_database(path)
    monkeypatch.setitem(schema.MIGRATIONS, 2, "ALTER TABLE posts ADD COLUMN x TEXT; THIS IS NOT SQL;")
    with pytest.raises(sqlite3.Error):
        connect(path)
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1                       # version not bumped
    assert "x" not in [r[1] for r in raw.execute("PRAGMA table_info(posts)")]           # half-applied change undone


def test_whisper_visibility_in_feed(conn):
    cid, (a, b) = make_campaign(conn, names=("Ана", "Борис"))
    with conn:
        repo.add_post(conn, cid, None, "публично", author_id=a)
        repo.add_post(conn, cid, None, "только Борису", author_id=a, visibility="restricted", viewers={b})
    c = repo.add_character(conn, cid, "Вера")
    seen = lambda v: [p["body"] for p in repo.feed(conn, cid, viewer_id=v)]
    assert seen(a) == ["публично", "только Борису"]     # the author sees it
    assert seen(b) == ["публично", "только Борису"]
    assert seen(c) == ["публично"]
    assert seen(None) == ["публично", "только Борису"]
