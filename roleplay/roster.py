"""Cast files and roster operations: load, create, edit, export characters and NPCs.

A cast file is JSON: {"settings": {...}, "characters": [...], "npcs": [...]}.
"""
from __future__ import annotations

import json
import sqlite3

from .db import repo


class RosterError(ValueError):
    pass


def load_roster(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise RosterError(f"не удалось прочитать файл состава {path}: {e}") from e
    if not isinstance(data, dict):
        raise RosterError("файл состава должен быть JSON-объектом с полями characters, npcs, settings")
    roster = {"settings": data.get("settings") or {}, "characters": data.get("characters") or [],
              "npcs": data.get("npcs") or [], "clocks": data.get("clocks") or []}
    for kind, allowed in (("characters", {*repo.CHARACTER_TEXT_FIELDS, "is_human"}),
                          ("npcs", {*repo.NPC_TEXT_FIELDS, "status"}),
                          ("clocks", {"name", "rounds", "consequence", "description"})):
        for item in roster[kind]:
            if not isinstance(item, dict) or not str(item.get("name", "")).strip():
                raise RosterError(f"{kind}: у каждого элемента должно быть имя")
            extra = set(item) - allowed
            if extra:
                raise RosterError(f"{kind}/{item['name']}: неизвестные поля {sorted(extra)}")
    return roster


def save_roster(path: str, roster: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(roster, f, ensure_ascii=False, indent=2)
        f.write("\n")


def add_to_campaign(conn: sqlite3.Connection, campaign_id: int, characters: list[dict], npcs: list[dict],
                    clocks: list[dict] | None = None) -> dict:
    """Adds characters and NPCs that do not exist yet (by name). Returns what was added and skipped."""
    have_c = {c["name"].casefold() for c in repo.list_characters(conn, campaign_id, active_only=False)}
    have_n = {n["name"].casefold() for n in repo.list_npcs(conn, campaign_id)}
    out = {"added": [], "skipped": []}
    for c in characters:
        if c["name"].casefold() in have_c:
            out["skipped"].append(c["name"])
            continue
        repo.add_character(conn, campaign_id, **c)
        out["added"].append(c["name"])
    for n in npcs:
        if n["name"].casefold() in have_n:
            out["skipped"].append(n["name"])
            continue
        repo.add_npc(conn, campaign_id, **n)
        out["added"].append(n["name"])
    have_k = {k["name"].casefold() for k in repo.list_clocks(conn, campaign_id)}
    for k in clocks or []:
        if k["name"].casefold() in have_k:
            out["skipped"].append(k["name"])
            continue
        repo.add_clock(conn, campaign_id, k["name"], int(k.get("rounds", 5)), consequence=k.get("consequence", ""),
                       description=k.get("description", ""))
        out["added"].append(k["name"])
    return out


def export_roster(conn: sqlite3.Connection, campaign_id: int) -> dict:
    keep_c = (*repo.CHARACTER_TEXT_FIELDS, "is_human")
    keep_n = (*repo.NPC_TEXT_FIELDS, "status")
    return {
        "settings": {k: v for k, v in repo.get_campaign(conn, campaign_id)["settings"].items()
                     if k in ("premise", "style", "narration_style", "narration_length")},
        "characters": [{k: (bool(c[k]) if k == "is_human" else c[k]) for k in keep_c}
                       for c in repo.list_characters(conn, campaign_id)],
        "npcs": [{k: n[k] for k in keep_n} for n in repo.list_npcs(conn, campaign_id)],
        "clocks": [{"name": k["name"], "rounds": k["rounds_left"], "consequence": k["consequence"],
                    "description": k["description"]} for k in repo.list_clocks(conn, campaign_id, "active")],
    }


def find_by_name(conn: sqlite3.Connection, campaign_id: int, name: str) -> tuple[str, dict]:
    """('character' | 'npc', row) by exact name or alias, case-insensitive. Raises RosterError."""
    wanted = name.strip().casefold()
    chars = [c for c in repo.list_characters(conn, campaign_id, active_only=False) if c["name"].casefold() == wanted]
    if chars:
        return "character", chars[0]
    npcs = [n for n in repo.list_npcs(conn, campaign_id)
            if wanted in (x.casefold() for x in repo.npc_names(n))]
    if len(npcs) == 1:
        return "npc", npcs[0]
    if len(npcs) > 1:
        raise RosterError(f"имя «{name}» подходит нескольким NPC: {', '.join(n['name'] for n in npcs)}")
    raise RosterError(f"нет персонажа или NPC с именем «{name}»")
