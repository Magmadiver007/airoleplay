"""Game master agent: every round it writes a chapter of the book.

The chapter retells the previous round in literary prose (what each character did,
who succeeded and who failed) and continues the story. Conflicts are resolved by
dice in the engine; the master receives the results as facts and turns them into
plot. The master also keeps hidden notes (the secret storyline) that characters
never see.
"""
from __future__ import annotations

import json
import re

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo

NOTES_KEY = "gm_notes"

# Settings "narration_style": a preset key or any free text.
STYLE_PRESETS = {
    "book": "Литературная проза, как страница приключенческого романа: образный язык, живые детали, ритм, "
            "диалоги и действия вплетены в повествование.",
    "noir": "Мрачный нуар: короткие рубленые фразы, дождь, тени, циничные сравнения, ощущение западни.",
    "chronicle": "Сдержанная летопись: ровный повествовательный тон, ясные факты и последствия, минимум эмоций.",
    "epic": "Эпическая сага: торжественный слог, размах, метафоры, героический пафос.",
    "fairytale": "Сказочный тон: простой тёплый язык, лёгкая ирония, добрые и жутковатые чудеса.",
}
# Settings "narration_length".
LENGTHS = {
    "short": "1-2 абзаца (около 100 слов)",
    "medium": "2-4 абзаца (около 200 слов)",
    "long": "4-6 абзацев (около 350 слов)",
}

_SYSTEM = """Ты мастер ролевой игры и одновременно автор книги, которую читают игроки. Каждый раунд ты пишешь новую главу.
{world}{style}Стиль повествования: {narration}
Объём главы: {length}.
Как писать главу:
1. Сначала художественно перескажи, что произошло в прошлом раунде, строго по протоколу: действия и слова каждого персонажа (речь передавай литературно, не копируй дословно), удачи и неудачи. Провал показывай сюжетом («не хватило проворства», «его опередили»), а не цифрами.
2. Затем покажи, к чему это привело, и продолжи историю: новая ситуация, угроза или зацепка, на которую персонажи смогут отреагировать в следующем раунде. Закончи главу открытым моментом и не решай за персонажей, что они сделают дальше.
Правила:
- Не упоминай игровую механику: очки действий, броски, кубики, раунды, протокол.
- Не выдумывай успехов, которых не было в протоколе, и не пропускай провалов.
- Тайные намерения и заметки видишь только ты: не выдавай их прямо, показывай лишь то, что видно со стороны, а секреты открывай событиями.
- Не повторяй прошлые главы.
Ответь ТОЛЬКО JSON-объектом:
{{"scene": "текст главы", "notes": "обновлённые тайные заметки: скрытый сюжет, ближайшие повороты, кто что знает"}}"""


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


def style_text(settings: dict) -> str:
    key = str(settings.get("narration_style") or "book")
    return STYLE_PRESETS.get(key, key)   # unknown key = free-form description of the style


class GameMaster:
    def __init__(self, router: ModelRouter, role: str = "gm", previous_chapters: int = 2):
        self.router = router
        self.role = role
        self.previous_chapters = previous_chapters

    def __call__(self, ctx: dict) -> str:
        return self.narrate_round(ctx)

    # -- what the master knows about the previous round --------------------------
    def _conflict_facts(self, round_id: int | None) -> str:
        if round_id is None:
            return "(прошлого раунда не было)"
        lines = []
        for c in repo.conflicts_for_round(self.router.conn, round_id):
            rolls = ", ".join(f"{e['name']} {e['total']}" for e in c["entries"])
            what = "за предмет" if c["kind"] == "use" else "за внимание"
            lines.append(f"- Спор {what} «{c['target']}»: {rolls}; победил {c['winner']}.")
        return "\n".join(lines) or "(споров не было)"

    def _protocol(self, round_id: int | None) -> str:
        """Everything the characters did in the round, with outcomes and private intents."""
        if round_id is None:
            return "(прошлого раунда не было)"
        rows = self.router.conn.execute(
            "SELECT ch.name AS name, a.action_type, a.target, a.post, a.intent, a.status, a.note"
            " FROM actions a JOIN characters ch ON ch.id = a.character_id"
            " WHERE a.round_id = ? AND a.action_type NOT IN ('wait', 'end_turn') ORDER BY a.id LIMIT 40",
            (round_id,),
        ).fetchall()
        lines = []
        for r in rows:
            if r["status"] == "rejected" and r["note"] == "lost_conflict":
                outcome = ("ПРОВАЛ: собеседник не обратил на него внимания" if r["action_type"] == "talk"
                           else "ПРОВАЛ: его опередил соперник")
            elif r["status"] == "rejected":
                outcome = "ПРОВАЛ: не хватило сил и времени"
            else:
                outcome = "успех"
            said = f"; сказано или сделано: «{r['post']}»" if r["post"] else ""
            intent = f"; тайное намерение (знаешь только ты): {r['intent']}" if r["intent"] else ""
            lines.append(f"- {r['name']}: {r['action_type']} «{r['target']}»{said}; итог: {outcome}{intent}")
        return "\n".join(lines) or "(персонажи ничего не делали)"

    # -- the chapter -----------------------------------------------------------------
    def narrate_round(self, ctx: dict) -> str:
        conn = self.router.conn
        cid, rid, number = ctx["campaign_id"], ctx["round_id"], ctx["round_number"]
        settings = repo.get_campaign(conn, cid)["settings"]
        cast = "\n".join(
            f"- {c['name']}: {c['personality']}; цели: {c['goals']}; секреты: {c['secrets']}"
            for c in repo.list_characters(conn, cid)
        )
        notes = repo.get_world(conn, cid, NOTES_KEY)
        previous = "\n\n".join(
            f"[Глава {c['round_number']}] {c['body']}" for c in repo.chapters(conn, cid, self.previous_chapters)
        ) or "(книга ещё не начата)"
        system = _SYSTEM.format(
            world=f"Мир: {settings['premise']}\n" if settings.get("premise") else "",
            style=f"Тон и допустимое содержание: {settings['style']}\n" if settings.get("style") else "",
            narration=style_text(settings),
            length=LENGTHS.get(settings.get("narration_length", "medium"), LENGTHS["medium"]),
        )
        prev_round = ctx.get("previous_round_id")
        base_user = (
            f"Раунд {number}.\nУчастники:\n{cast}\n\n"
            f"Твои тайные заметки (игроки их не видят): "
            f"{notes or '(пусто: придумай завязку и тайную сюжетную линию)'}\n\n"
            f"Последние главы книги:\n{previous}\n\n"
            f"Протокол прошлого раунда (что делали персонажи):\n{self._protocol(prev_round)}\n\n"
            f"Итоги споров прошлого раунда:\n{self._conflict_facts(prev_round)}\n\n"
            + ("Это первый раунд: напиши вступительную главу, представь героев и сцену."
               if number == 1 else "Напиши следующую главу.")
        )
        error = None
        fallback = ""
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
                error, fallback = str(e), raw.strip()
                continue
            if new_notes:
                repo.set_world(conn, cid, NOTES_KEY, new_notes)
            return scene
        # The model never produced JSON: better to show its text as the chapter than to stop the game.
        return fallback
