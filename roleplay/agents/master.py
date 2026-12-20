"""Game master agent: narrates every round, keeps hidden notes (secret plot).

Conflicts are resolved by dice in the engine; the master receives the results as
facts and weaves their consequences into the next scene.
"""
from __future__ import annotations

import json
import re

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo

NOTES_KEY = "gm_notes"

_SYSTEM = """Ты мастер ролевой игры. Ведёшь историю для нескольких игроков-персонажей.
{world}{style}
Правила:
- Пиши сцену на русском, 3-6 предложений, в настоящем времени, от третьего лица.
- Описывай только мир, события и то, что заметили все присутствующие. Не пиши за персонажей их реплики, мысли и решения.
- Итоги бросков кубика и действий прошлого раунда это факты: последствия должны отразиться в сцене.
- Двигай сюжет: вводи новые обстоятельства, зацепки, угрозы. Не повторяй прошлую сцену.
- Тайные заметки видишь только ты: не раскрывай их прямо, подводи к ним событиями.
Ответь ТОЛЬКО JSON-объектом:
{{"scene": "текст сцены", "notes": "обновлённые тайные заметки: скрытый сюжет, ближайшие повороты, кто что знает"}}"""


def parse_gm_reply(raw: str) -> tuple[str, str | None]:
    """Returns (scene, notes). Tolerates fences and chatter; raises ValueError if there is no scene."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE).strip()
    data = None
    for candidate in (text, (re.search(r"\{.*\}", text, re.DOTALL) or [None])[0] if "{" in text else None):
        if candidate:
            try:
                data = json.loads(candidate)
                break
            except json.JSONDecodeError:
                continue
    if not isinstance(data, dict) or not str(data.get("scene", "")).strip():
        raise ValueError("в ответе мастера нет поля scene")
    notes = data.get("notes")
    return str(data["scene"]).strip(), (str(notes).strip() if notes else None)


class GameMaster:
    def __init__(self, router: ModelRouter, role: str = "gm", recent_posts: int = 15):
        self.router = router
        self.role = role
        self.recent_posts = recent_posts

    def __call__(self, ctx: dict) -> str:
        return self.narrate_round(ctx)

    def _conflict_facts(self, round_id: int | None) -> str:
        if round_id is None:
            return "(прошлого раунда не было)"
        lines = []
        for c in repo.conflicts_for_round(self.router.conn, round_id):
            rolls = ", ".join(f"{e['name']} {e['total']}" for e in c["entries"])
            what = "за предмет" if c["kind"] == "use" else "за внимание"
            lines.append(f"- Спор {what} «{c['target']}»: {rolls}; победил {c['winner']}.")
        return "\n".join(lines) or "(споров не было)"

    def _intents(self, round_id: int | None) -> str:
        """What the characters meant to do (their private intent): only the master sees it."""
        if round_id is None:
            return "(нет)"
        rows = self.router.conn.execute(
            "SELECT ch.name AS name, a.action_type, a.target, a.intent FROM actions a"
            " JOIN characters ch ON ch.id = a.character_id"
            " WHERE a.round_id = ? AND a.intent != '' ORDER BY a.id DESC LIMIT 12", (round_id,)
        ).fetchall()[::-1]
        return "\n".join(f"- {r['name']} ({r['action_type']} {r['target']}): {r['intent']}" for r in rows) or "(нет)"

    def narrate_round(self, ctx: dict) -> str:
        conn = self.router.conn
        cid, rid, number = ctx["campaign_id"], ctx["round_id"], ctx["round_number"]
        settings = repo.get_campaign(conn, cid)["settings"]
        cast = "\n".join(
            f"- {c['name']}: {c['personality']}; цели: {c['goals']}; секреты: {c['secrets']}"
            for c in repo.list_characters(conn, cid)
        )
        notes = repo.get_world(conn, cid, NOTES_KEY)
        feed = repo.feed(conn, cid, limit=self.recent_posts)  # the master sees everything
        history = "\n".join(f"[{p['author']}] {p['body']}" for p in feed) or "(история ещё не началась)"
        system = _SYSTEM.format(
            world=f"Мир: {settings['premise']}\n" if settings.get("premise") else "",
            style=f"Стиль и тон: {settings['style']}\n" if settings.get("style") else "",
        )
        base_user = (
            f"Раунд {number}.\nУчастники:\n{cast}\n\n"
            f"Твои тайные заметки (игроки их не видят): "
            f"{notes or '(пусто: придумай завязку и тайную сюжетную линию)'}\n\n"
            f"Итоги бросков прошлого раунда:\n{self._conflict_facts(ctx.get('previous_round_id'))}\n\n"
            f"Тайные намерения персонажей в прошлом раунде (видишь только ты):\n{self._intents(ctx.get('previous_round_id'))}\n\n"
            f"Последние события:\n{history}\n\n"
            + ("Это первый раунд: открой историю." if number == 1 else "Опиши следующую сцену.")
        )
        error = None
        for attempt in (0, 1):
            user = base_user + (f"\n\nПрошлый ответ не подошёл: {error}. Верни JSON с полем scene." if error else "")
            raw = self.router.complete(
                role=self.role, system=system, messages=[Message("user", user)],
                operation_id=f"gm:narrate:c{cid}:r{rid}:a{attempt}",
                campaign_id=cid, round_id=rid, json_mode=True,
            )
            try:
                scene, new_notes = parse_gm_reply(raw)
            except ValueError as e:
                error = str(e)
                fallback = raw.strip()
                continue
            if new_notes:
                repo.set_world(conn, cid, NOTES_KEY, new_notes)
            return scene
        # The model never produced JSON: better to show its text as the scene than to stop the game.
        return fallback
