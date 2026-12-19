"""Thin data-access helpers.

Convention: top-level helpers (create_campaign, add_character, update_settings)
commit themselves. Low-level helpers (add_event, add_post) never commit; the
caller wraps them in `with conn:` so a whole step is one transaction.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

DEFAULT_SETTINGS: dict[str, Any] = {
    "ap_per_round": 4,
    "free_talk_limit": 3,        # free lines in an already started conversation
    "max_slots_per_round": 50,   # safety limit against endless rounds
    "max_calls_per_round": None, # LLM call budget per round
    "max_cost": None,            # total LLM cost budget for the campaign
    "seed": 0,                   # makes turn order reproducible
}


def create_campaign(conn: sqlite3.Connection, name: str, settings: dict | None = None) -> int:
    merged = {**DEFAULT_SETTINGS, **(settings or {})}
    with conn:
        cur = conn.execute(
            "INSERT INTO campaigns(name, settings) VALUES (?, ?)",
            (name, json.dumps(merged, ensure_ascii=False)),
        )
    return cur.lastrowid


def get_campaign(conn: sqlite3.Connection, campaign_id: int) -> dict:
    row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if row is None:
        raise KeyError(f"campaign {campaign_id} not found")
    data = dict(row)
    data["settings"] = json.loads(data["settings"])
    return data


def update_settings(conn: sqlite3.Connection, campaign_id: int, **changes: Any) -> None:
    settings = get_campaign(conn, campaign_id)["settings"]
    settings.update(changes)
    with conn:
        conn.execute(
            "UPDATE campaigns SET settings = ? WHERE id = ?",
            (json.dumps(settings, ensure_ascii=False), campaign_id),
        )


def add_character(
    conn: sqlite3.Connection,
    campaign_id: int,
    name: str,
    *,
    bio: str = "",
    personality: str = "",
    speech_style: str = "",
    goals: str = "",
    secrets: str = "",
    is_human: bool = False,
    location: str = "",
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO characters(campaign_id, name, bio, personality, speech_style,"
            " goals, secrets, is_human) VALUES (?,?,?,?,?,?,?,?)",
            (campaign_id, name, bio, personality, speech_style, goals, secrets, int(is_human)),
        )
        conn.execute(
            "INSERT INTO character_state(character_id, location) VALUES (?, ?)",
            (cur.lastrowid, location),
        )
    return cur.lastrowid


def get_character(conn: sqlite3.Connection, character_id: int) -> dict:
    row = conn.execute("SELECT * FROM characters WHERE id = ?", (character_id,)).fetchone()
    if row is None:
        raise KeyError(f"character {character_id} not found")
    return dict(row)


def list_characters(conn: sqlite3.Connection, campaign_id: int, active_only: bool = True) -> list[dict]:
    sql = "SELECT * FROM characters WHERE campaign_id = ?"
    if active_only:
        sql += " AND active = 1"
    return [dict(r) for r in conn.execute(sql + " ORDER BY id", (campaign_id,))]


def get_state(conn: sqlite3.Connection, character_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM character_state WHERE character_id = ?", (character_id,)
    ).fetchone()
    if row is None:
        raise KeyError(f"state for character {character_id} not found")
    return dict(row)


def add_event(conn, campaign_id: int, round_id: int | None, type_: str, payload: dict) -> int:
    cur = conn.execute(
        "INSERT INTO events(campaign_id, round_id, type, payload) VALUES (?,?,?,?)",
        (campaign_id, round_id, type_, json.dumps(payload, ensure_ascii=False)),
    )
    return cur.lastrowid


def add_post(
    conn,
    campaign_id: int,
    round_id: int | None,
    body: str,
    *,
    author_id: int | None = None,
    kind: str = "character",
    action_id: int | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO posts(campaign_id, round_id, author_id, kind, body, action_id)"
        " VALUES (?,?,?,?,?,?)",
        (campaign_id, round_id, author_id, kind, body, action_id),
    )
    return cur.lastrowid


def feed(conn: sqlite3.Connection, campaign_id: int, limit: int | None = None) -> list[dict]:
    """Posts in order, with author names (NULL author = game master)."""
    sql = (
        "SELECT p.id, p.round_id, p.kind, p.body, COALESCE(c.name, 'Мастер') AS author,"
        " r.number AS round_number FROM posts p"
        " LEFT JOIN characters c ON c.id = p.author_id"
        " LEFT JOIN rounds r ON r.id = p.round_id"
        " WHERE p.campaign_id = ? ORDER BY p.id"
    )
    rows = [dict(r) for r in conn.execute(sql, (campaign_id,))]
    return rows[-limit:] if limit else rows
