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
