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
    "max_actions_per_round": 8,  # per character, free talk lines included
    "premise": "",               # setting of the campaign, known to everybody
    "style": "",                 # tone and content rules for the game master and characters
    "narration_style": "book",   # preset (book, noir, chronicle, epic, fairytale) or free text
    "narration_length": "medium",  # short | medium | long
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
    visibility: str = "public",
    viewers: tuple[int, ...] | set[int] = (),
    is_chapter: bool = False,
) -> int:
    """visibility 'public' is seen by everybody; 'restricted' only by the author and `viewers`
    (the game master sees everything)."""
    cur = conn.execute(
        "INSERT INTO posts(campaign_id, round_id, author_id, kind, body, action_id, visibility, is_chapter)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (campaign_id, round_id, author_id, kind, body, action_id, visibility, int(is_chapter)),
    )
    for viewer in viewers:
        conn.execute("INSERT OR IGNORE INTO post_viewers(post_id, character_id) VALUES (?, ?)",
                     (cur.lastrowid, viewer))
    return cur.lastrowid


def feed(conn: sqlite3.Connection, campaign_id: int, limit: int | None = None,
         viewer_id: int | None = None) -> list[dict]:
    """Posts in order. viewer_id=None is the game master's view (everything);
    otherwise only what that character may see."""
    sql = (
        "SELECT p.id, p.round_id, p.kind, p.body, p.visibility, p.is_chapter, COALESCE(c.name, 'Мастер') AS author,"
        " r.number AS round_number FROM posts p"
        " LEFT JOIN characters c ON c.id = p.author_id"
        " LEFT JOIN rounds r ON r.id = p.round_id"
        " WHERE p.campaign_id = ? AND (? IS NULL OR p.visibility = 'public' OR p.author_id = ?"
        " OR EXISTS (SELECT 1 FROM post_viewers v WHERE v.post_id = p.id AND v.character_id = ?))"
        " ORDER BY p.id"
    )
    rows = [dict(r) for r in conn.execute(sql, (campaign_id, viewer_id, viewer_id, viewer_id))]
    return rows[-limit:] if limit else rows


def chapters(conn: sqlite3.Connection, campaign_id: int, limit: int = 3) -> list[dict]:
    """The game master's chapters (the book so far), oldest first, last `limit` of them."""
    rows = conn.execute(
        "SELECT p.id, p.round_id, r.number AS round_number, p.body FROM posts p"
        " LEFT JOIN rounds r ON r.id = p.round_id"
        " WHERE p.campaign_id = ? AND p.is_chapter = 1 ORDER BY p.id", (campaign_id,),
    ).fetchall()
    return [dict(r) for r in rows][-limit:]


def round_posts(conn: sqlite3.Connection, campaign_id: int, round_id: int,
                viewer_id: int | None = None, limit: int | None = None) -> list[dict]:
    """Posts of one round that the viewer may see, chapters excluded."""
    posts = [p for p in feed(conn, campaign_id, viewer_id=viewer_id)
             if p["round_id"] == round_id and not p["is_chapter"]]
    return posts[-limit:] if limit else posts


def get_world(conn: sqlite3.Connection, campaign_id: int, key: str, default: str = "") -> str:
    row = conn.execute(
        "SELECT value FROM world_state WHERE campaign_id = ? AND key = ?", (campaign_id, key)
    ).fetchone()
    return row["value"] if row else default


def set_world(conn: sqlite3.Connection, campaign_id: int, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO world_state(campaign_id, key, value) VALUES (?,?,?)"
            " ON CONFLICT(campaign_id, key) DO UPDATE SET value = excluded.value",
            (campaign_id, key, value),
        )


def conflicts_for_round(conn: sqlite3.Connection, round_id: int) -> list[dict]:
    """Resolved dice conflicts of a round, with names and rolls (for the game master)."""
    out = []
    for c in conn.execute("SELECT * FROM conflicts WHERE round_id = ? ORDER BY id", (round_id,)):
        entries = [
            dict(e) for e in conn.execute(
                "SELECT ch.name AS name, e.character_id, e.roll, e.modifier, e.rolls"
                " FROM conflict_entries e JOIN characters ch ON ch.id = e.character_id"
                " WHERE e.conflict_id = ? ORDER BY e.character_id", (c["id"],))
        ]
        winner = next((e["name"] for e in entries if e["character_id"] == c["winner_character_id"]), "")
        out.append({"id": c["id"], "kind": c["kind"], "target": c["target"], "winner": winner,
                    "entries": [{**e, "total": e["roll"] + e["modifier"]} for e in entries]})
    return out
