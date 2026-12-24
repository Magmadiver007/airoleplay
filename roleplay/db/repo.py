"""Thin data-access helpers.

Convention: top-level helpers (create_campaign, add_character, update_settings)
commit themselves. Low-level helpers (add_event, add_post) never commit; the
caller wraps them in `with conn:` so a whole step is one transaction.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..text import tokens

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


# ---- characters: editing ------------------------------------------------------------------
CHARACTER_TEXT_FIELDS = ("name", "bio", "personality", "speech_style", "goals", "secrets")


def update_character(conn: sqlite3.Connection, character_id: int, **fields: Any) -> None:
    allowed = {*CHARACTER_TEXT_FIELDS, "is_human", "active"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"unknown character fields: {sorted(unknown)}")
    if not fields:
        return
    values = [int(v) if k in ("is_human", "active") else v for k, v in fields.items()]
    with conn:
        conn.execute(f"UPDATE characters SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     (*values, character_id))


# ---- NPCs: named non-player characters, led by the game master ----------------------------------
NPC_STATUSES = ("hidden", "active", "gone", "dead")   # hidden: exists, not yet introduced to the players
NPC_TEXT_FIELDS = ("name", "aliases", "role", "description", "personality", "speech_style",
                   "backstory", "goals", "secrets", "location")


def add_npc(conn: sqlite3.Connection, campaign_id: int, name: str, *, status: str = "active", **fields: str) -> int:
    unknown = set(fields) - set(NPC_TEXT_FIELDS)
    if unknown or status not in NPC_STATUSES or not name.strip():
        raise ValueError(f"bad NPC: unknown fields {sorted(unknown)}, status {status!r}, name {name!r}")
    cols = ["campaign_id", "name", "status", *fields]
    with conn:
        cur = conn.execute(
            f"INSERT INTO npcs({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            (campaign_id, name.strip(), status, *fields.values()),
        )
    return cur.lastrowid


def get_npc(conn: sqlite3.Connection, npc_id: int) -> dict:
    row = conn.execute("SELECT * FROM npcs WHERE id = ?", (npc_id,)).fetchone()
    if row is None:
        raise KeyError(f"npc {npc_id} not found")
    return dict(row)


def list_npcs(conn: sqlite3.Connection, campaign_id: int, statuses: tuple[str, ...] | None = None) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM npcs WHERE campaign_id = ? ORDER BY id", (campaign_id,))]
    return [r for r in rows if statuses is None or r["status"] in statuses]


def update_npc(conn: sqlite3.Connection, npc_id: int, **fields: str) -> None:
    unknown = set(fields) - {*NPC_TEXT_FIELDS, "status"}
    if unknown or ("status" in fields and fields["status"] not in NPC_STATUSES):
        raise ValueError(f"bad NPC update: {fields}")
    if not fields:
        return
    with conn:
        conn.execute(f"UPDATE npcs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), npc_id))


def npc_names(npc: dict) -> list[str]:
    return [npc["name"], *[a.strip() for a in npc["aliases"].split(",") if a.strip()]]


def find_npc(conn: sqlite3.Connection, campaign_id: int, text: str) -> dict | None:
    """Resolve a free-form target ("десятник стражи") to a registered NPC by name or alias.
    Exact match wins; otherwise one name must be contained in the other word-wise."""
    wanted = text.strip().casefold()
    if not wanted:
        return None
    wanted_tokens = tokens(wanted)
    best, best_score = None, 0
    for npc in list_npcs(conn, campaign_id):
        for name in npc_names(npc):
            if name.casefold() == wanted:
                return npc
            name_tokens = tokens(name)
            if name_tokens and wanted_tokens and (name_tokens <= wanted_tokens or wanted_tokens <= name_tokens):
                score = len(name_tokens & wanted_tokens)
                if score > best_score:
                    best, best_score = npc, score
    return best


# ---- facts: what the master has established, and what changed in each chapter ----------------------
def add_fact(conn: sqlite3.Connection, campaign_id: int, round_id: int | None, kind: str, text: str) -> int:
    if kind not in ("established", "change") or not text.strip():
        raise ValueError(f"bad fact: {kind!r} {text!r}")
    with conn:
        cur = conn.execute("INSERT INTO facts(campaign_id, round_id, kind, text) VALUES (?,?,?,?)",
                           (campaign_id, round_id, kind, text.strip()))
    return cur.lastrowid


def list_facts(conn: sqlite3.Connection, campaign_id: int, kind: str | None = None, limit: int | None = None,
               round_id: int | None = None) -> list[dict]:
    sql, args = "SELECT * FROM facts WHERE campaign_id = ?", [campaign_id]
    if kind:
        sql, args = sql + " AND kind = ?", args + [kind]
    if round_id is not None:
        sql, args = sql + " AND round_id = ?", args + [round_id]
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", args)]
    return rows[-limit:] if limit else rows


# ---- clocks: threats that tick down by themselves, whatever the players do ----------------------------
def add_clock(conn: sqlite3.Connection, campaign_id: int, name: str, rounds: int, *, consequence: str = "",
              description: str = "", created_round: int = 0) -> int:
    if not name.strip() or rounds < 1:
        raise ValueError("a clock needs a name and at least one round")
    with conn:
        cur = conn.execute(
            "INSERT INTO clocks(campaign_id, name, description, consequence, rounds_left, created_round)"
            " VALUES (?,?,?,?,?,?)", (campaign_id, name.strip(), description, consequence, int(rounds), created_round))
    return cur.lastrowid


def list_clocks(conn: sqlite3.Connection, campaign_id: int, status: str | None = None) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM clocks WHERE campaign_id = ? ORDER BY id", (campaign_id,))]
    return [r for r in rows if status is None or r["status"] == status]


def find_clock(conn: sqlite3.Connection, campaign_id: int, name: str) -> dict | None:
    wanted = name.strip().casefold()
    return next((c for c in list_clocks(conn, campaign_id) if c["name"].casefold() == wanted), None)


def update_clock(conn: sqlite3.Connection, clock_id: int, action: str) -> None:
    """stop: the threat is gone; delay: one more round; advance: one round closer."""
    delta = {"delay": 1, "advance": -1}.get(action)
    with conn:
        if action == "stop":
            conn.execute("UPDATE clocks SET status = 'stopped' WHERE id = ? AND status = 'active'", (clock_id,))
        elif delta is not None:
            conn.execute("UPDATE clocks SET rounds_left = MAX(1, rounds_left + ?) WHERE id = ? AND status = 'active'",
                         (delta, clock_id))
        else:
            raise ValueError(f"unknown clock action {action!r}")


def tick_clocks(conn: sqlite3.Connection, campaign_id: int, round_number: int) -> list[dict]:
    """Called when chapter `round_number` is written. Every active clock created earlier loses one round,
    once per round (safe to call again). Returns the clocks that fire in this chapter."""
    with conn:
        for c in conn.execute("SELECT id, rounds_left FROM clocks WHERE campaign_id = ? AND status = 'active'"
                              " AND created_round < ? AND last_tick_round < ?",
                              (campaign_id, round_number, round_number)).fetchall():
            left = c["rounds_left"] - 1
            if left <= 0:
                conn.execute("UPDATE clocks SET rounds_left = 0, status = 'fired', fired_round = ?, last_tick_round = ?"
                             " WHERE id = ?", (round_number, round_number, c["id"]))
            else:
                conn.execute("UPDATE clocks SET rounds_left = ?, last_tick_round = ? WHERE id = ?",
                             (left, round_number, c["id"]))
    return [c for c in list_clocks(conn, campaign_id, "fired") if c["fired_round"] == round_number]
