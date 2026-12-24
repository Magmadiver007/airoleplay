"""Game master agent: every round it writes a chapter of the book.

The chapter retells the previous round in literary prose (what each character did,
who succeeded and who failed) and continues the story. Conflicts are resolved by
dice in the engine; the master receives the results as facts and turns them into
plot.

The master also leads the NPCs (they take no turns: they act and talk inside the
chapters according to their character, past and goals), keeps hidden notes (the secret
storyline) and a public summary of the book so far. Characters never see the notes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo
from ..text import tokens

NOTES_KEY = "gm_notes"
SUMMARY_KEY = "story_summary"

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
2. Затем покажи, к чему это привело, и продолжи историю: новая ситуация, угроза или зацепка, на которую персонажи смогут отреагировать в следующем раунде. Закончи главу открытым моментом и не решай за персонажей игроков, что они сделают дальше.
NPC (действующие лица): они не ходят по раундам, их ведёшь ты. Они живут по своим характерам, целям и тайнам: приходят и уходят, лгут, помогают, мешают, действуют за кадром. Если персонаж игрока обратился к NPC (в протоколе talk с его именем), ответь в главе от лица NPC в его манере. Если персонаж проиграл спор за внимание NPC, NPC его не заметил или отмахнулся. Скрытых (hidden) NPC вводи в сюжет, когда это уместно. Цели и секреты NPC не раскрывай без причины и только поступками.
Победы и провалы:
- Выигранный спор за внимание NPC обязывает NPC дать содержательный ответ или совершить поступок: правду, ложь, часть правды, встречное требование, торг. Отмолчаться он не может.
- Провал всегда создаёт осложнение или закрывает прежний путь: тем же способом повторить попытку уже нельзя. Не вознаграждай провалившегося: заслуга принадлежит тому, кто выиграл, а не тому, кто просто был рядом.
- Догадки и предположения персонажей («кажется», «наверное», «может быть») не становятся фактами мира, пока ты сам не подтвердишь их событием. Не превращай чужие реплики в истину автоматически.
Двигай мир сам:
- В каждой главе хотя бы одно важное изменение не зависит от игроков: ход NPC, сила мира, срок истёк. Перечисли такие изменения в поле changes.
- Всегда держи минимум одни активные часы угрозы (clocks): обратный отсчёт до события, которое случится само, если никто не вмешается. Если часов нет, создай их через new_clocks. Если срок часов истёк, последствие ДОЛЖНО произойти в этой главе.
- Факты, которые ты прочно установил и которым нельзя противоречить дальше, перечисляй в facts.
Правила:
- Не упоминай игровую механику: очки действий, броски, кубики, раунды, протокол.
- Не выдумывай успехов, которых не было в протоколе, и не пропускай провалов.
- ГЛАВА ПУБЛИЧНА: её читают сразу все персонажи и узнают из неё всё, что в ней написано. Поэтому описывай только то, что можно увидеть и услышать со стороны. Внутренние мысли, воспоминания, цели, долги, прошлое и секреты (персонажей и NPC) из блоков «Внутренний мир» никогда не озвучивай и не пересказывай, даже намёком, пока они сами не раскрыты вслух или поступками (это видно в протоколе, в поле «сказано»). Состояние показывай только внешне: дрожит, отводит глаза, молчит.
- Тайные намерения и заметки видишь только ты. Секреты открывай событиями сюжета, а не пересказом чужих мыслей.
- Не повторяй прошлые главы. Если в протоколе персонажи по сути топчутся на месте (идут следом, смотрят, ждут, повторяют одно и то же), не растягивай этот эпизод: введи новое событие, поворот, вмешательство NPC или находку, которые сдвинут сюжет.
Ответь ТОЛЬКО JSON-объектом:
{{"scene": "текст главы",
 "notes": "обновлённые тайные заметки: скрытый сюжет, ближайшие повороты, кто что знает",
 "summary": "краткое публичное содержание ВСЕЙ книги на сейчас (5-8 предложений): только то, что знают все; секретов не включай",
 "new_npcs": [{{"name": "...", "aliases": "другие названия через запятую", "role": "...", "description": "что видят все", "personality": "...", "speech_style": "...", "backstory": "...", "goals": "...", "secrets": "...", "location": "...", "status": "active"}}],
 "npc_updates": [{{"name": "имя уже существующего NPC", "status": "active|hidden|gone|dead", "location": "...", "goals": "..."}}],
 "changes": ["что изменилось в мире"],
 "facts": ["прочно установленный факт"],
 "new_clocks": [], "clock_updates": []}}
changes: 1-3 коротких пункта о том, что КОНКРЕТНО изменилось в мире в этой главе. facts: 0-5 прочно установленных фактов. new_clocks: [{{"name": "...", "description": "что надвигается", "rounds": 3, "consequence": "что случится, когда время выйдет"}}], не больше 2. clock_updates: [{{"name": "имя существующих часов", "action": "stop|delay|advance"}}], если игроки остановили, задержали или приблизили угрозу.
new_npcs: только новые значимые персонажи с именем, которых ты ввёл в этой главе (безымянных стражников и прохожих не регистрируй). npc_updates: только если что-то изменилось (NPC вышел на сцену, ушёл, погиб, сменил цель). Пустые списки допустимы."""


@dataclass
class GMReply:
    scene: str
    notes: str | None = None
    summary: str | None = None
    new_npcs: list[dict] = field(default_factory=list)
    npc_updates: list[dict] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    new_clocks: list[dict] = field(default_factory=list)
    clock_updates: list[dict] = field(default_factory=list)


def _json_object(raw: str):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE).strip()
    for candidate in (text, (re.search(r"\{.*\}", text, re.DOTALL) or [None])[0] if "{" in text else None):
        if candidate:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    return None


def _clean_npc(item, allow_status: bool = True) -> dict | None:
    """Keep only known text fields; ignore garbage from the model."""
    if not isinstance(item, dict) or not str(item.get("name", "")).strip():
        return None
    out = {"name": str(item["name"]).strip()}
    for f in (*repo.NPC_TEXT_FIELDS[1:], "status"):
        value = item.get(f)
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        if isinstance(value, str) and value.strip():
            out[f] = value.strip()
    if out.get("status") not in (*repo.NPC_STATUSES, None):
        del out["status"]
    return out


def parse_gm_full(raw: str) -> GMReply:
    """Scene is required; everything else is optional and tolerant. Raises ValueError without a scene."""
    data = _json_object(raw)
    if not isinstance(data, dict) or not str(data.get("scene", "")).strip():
        raise ValueError("в ответе мастера нет поля scene")
    opt = lambda key: (str(data[key]).strip() or None) if data.get(key) else None
    new = [n for n in (_clean_npc(i) for i in (data.get("new_npcs") or [])[:3]) if n]
    upd = [n for n in (_clean_npc(i) for i in (data.get("npc_updates") or [])[:6]) if n]
    strings = lambda key, limit: [str(x).strip() for x in (data.get(key) or []) if isinstance(x, (str, int)) and str(x).strip()][:limit] \
        if isinstance(data.get(key), list) else []
    clocks = []
    for c in (data.get("new_clocks") or [])[:2] if isinstance(data.get("new_clocks"), list) else []:
        if isinstance(c, dict) and str(c.get("name", "")).strip() and str(c.get("rounds", "")).strip().isdigit() and int(c["rounds"]) >= 1:
            clocks.append({"name": str(c["name"]).strip(), "rounds": min(int(c["rounds"]), 20),
                           "description": str(c.get("description", "")).strip(), "consequence": str(c.get("consequence", "")).strip()})
    updates = [{"name": str(u["name"]).strip(), "action": u["action"]}
               for u in (data.get("clock_updates") or [])[:4] if isinstance(u, dict) and u.get("name")
               and u.get("action") in ("stop", "delay", "advance")] if isinstance(data.get("clock_updates"), list) else []
    return GMReply(str(data["scene"]).strip(), opt("notes"), opt("summary"), new, upd,
                   strings("changes", 4), strings("facts", 5), clocks, updates)


def parse_gm_reply(raw: str) -> tuple[str, str | None]:
    """Scene and notes only (kept for simple callers)."""
    reply = parse_gm_full(raw)
    return reply.scene, reply.notes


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
        won_attention = {c["winner_character_id"] for c in self.router.conn.execute(
            "SELECT winner_character_id FROM conflicts WHERE round_id = ? AND kind = 'talk'", (round_id,))}
        by_name = {c["name"]: c["id"] for c in repo.list_characters(self.router.conn, self._campaign_of(round_id), False)}
        lines = []
        for r in rows:
            if r["status"] == "rejected" and r["note"] == "lost_conflict":
                outcome = ("ПРОВАЛ: собеседник не обратил на него внимания" if r["action_type"] == "talk"
                           else "ПРОВАЛ: его опередил соперник")
            elif r["status"] == "rejected":
                outcome = "ПРОВАЛ: не хватило сил и времени"
            elif r["action_type"] == "talk" and by_name.get(r["name"]) in won_attention:
                outcome = "успех: победил в споре за внимание, NPC обязан дать ему содержательный ответ или поступок"
            else:
                outcome = "успех"
            said = f"; сказано или сделано: «{r['post']}»" if r["post"] else ""
            intent = f"; тайное намерение (знаешь только ты): {r['intent']}" if r["intent"] else ""
            lines.append(f"- {r['name']}: {r['action_type']} «{r['target']}»{said}; итог: {outcome}{intent}")
        return "\n".join(lines) or "(персонажи ничего не делали)"

    def _campaign_of(self, round_id: int) -> int:
        return self.router.conn.execute("SELECT campaign_id FROM rounds WHERE id = ?", (round_id,)).fetchone()[0]

    def _clock_block(self, cid: int, number: int, fired: list[dict]) -> str:
        lines = [f"- СРОК ИСТЁК: «{c['name']}». В этой главе ДОЛЖНО произойти: {c['consequence'] or c['description']}"
                 for c in fired]
        for c in repo.list_clocks(self.router.conn, cid, "active"):
            lines.append(f"- «{c['name']}»: осталось раундов {c['rounds_left']}. {c['description']} "
                         f"Если никто не вмешается: {c['consequence']}")
        return "\n".join(lines) or "(активных часов нет: создай их через new_clocks)"

    def _stagnating(self, round_id: int | None) -> bool:
        """True if the characters did mostly the same things in the last two rounds."""
        if round_id is None:
            return False
        conn = self.router.conn
        cur = conn.execute("SELECT campaign_id, number FROM rounds WHERE id = ?", (round_id,)).fetchone()
        before = conn.execute("SELECT id FROM rounds WHERE campaign_id = ? AND number = ?",
                              (cur["campaign_id"], cur["number"] - 1)).fetchone() if cur else None
        if not before:
            return False

        def signature(rid: int) -> set[tuple[str, str]]:
            rows = conn.execute("SELECT action_type, target FROM actions WHERE round_id = ? AND status = 'accepted'"
                                " AND action_type NOT IN ('wait', 'end_turn', 'talk')", (rid,)).fetchall()
            return {(r["action_type"], next(iter(sorted(tokens(r["target"]))), "")[:5]) for r in rows}

        a, b = signature(round_id), signature(before["id"])
        return len(a) >= 3 and len(b) >= 3 and len(a & b) / len(a | b) >= 0.4

    def _npc_block(self, npcs: list[dict]) -> str:
        if not npcs:
            return "(NPC нет: вводи значимых персонажей через new_npcs)"
        lines = []
        for n in npcs:
            aka = f" (также: {n['aliases']})" if n["aliases"] else ""
            lines.append(
                f"- {n['name']}{aka} [{n['status']}; {n['role']}; {n['location']}]\n"
                f"  Что видят все: {n['description']}\n"
                f"  Внутренний мир (НЕ озвучивать): характер: {n['personality']}; манера речи: {n['speech_style']}; "
                f"предыстория: {n['backstory']}; цели: {n['goals']}; секреты: {n['secrets']}")
        return "\n".join(lines)

    # -- applying what the master decided about NPCs ------------------------------
    def _apply_npcs(self, cid: int, reply: GMReply) -> None:
        conn = self.router.conn
        for item in reply.new_npcs:
            if repo.find_npc(conn, cid, item["name"]):
                continue   # the model re-introduced somebody who already exists
            fields = {k: v for k, v in item.items() if k not in ("name", "status")}
            repo.add_npc(conn, cid, item["name"], status=item.get("status", "active"), **fields)
        for item in reply.npc_updates:
            npc = repo.find_npc(conn, cid, item["name"])
            if npc:
                repo.update_npc(conn, npc["id"], **{k: v for k, v in item.items() if k != "name"})

    def _apply_world(self, cid: int, round_id: int, number: int, reply: GMReply) -> None:
        conn = self.router.conn
        for text in reply.changes:
            repo.add_fact(conn, cid, round_id, "change", text)
        for text in reply.facts:
            repo.add_fact(conn, cid, round_id, "established", text)
        for item in reply.new_clocks:
            if not repo.find_clock(conn, cid, item["name"]):
                repo.add_clock(conn, cid, item["name"], item["rounds"], consequence=item["consequence"],
                               description=item["description"], created_round=number)
        for item in reply.clock_updates:
            clock = repo.find_clock(conn, cid, item["name"])
            if clock:
                repo.update_clock(conn, clock["id"], item["action"])

    # -- the chapter -----------------------------------------------------------------
    def narrate_round(self, ctx: dict) -> str:
        conn = self.router.conn
        cid, rid, number = ctx["campaign_id"], ctx["round_id"], ctx["round_number"]
        settings = repo.get_campaign(conn, cid)["settings"]
        characters = repo.list_characters(conn, cid)
        cast = "\n".join(f"- {c['name']}: {c['bio']} Характер: {c['personality']}." for c in characters)
        inner = "\n".join(f"- {c['name']}: цели: {c['goals']}; секреты: {c['secrets']}" for c in characters)
        npcs = repo.list_npcs(conn, cid, statuses=("active", "hidden", "dead"))
        notes = repo.get_world(conn, cid, NOTES_KEY)
        summary = repo.get_world(conn, cid, SUMMARY_KEY)
        previous = "\n\n".join(
            f"[Глава {c['round_number']}] {c['body']}" for c in repo.chapters(conn, cid, self.previous_chapters)
        ) or "(книга ещё не начата)"
        system = _SYSTEM.format(
            world=f"Мир: {settings['premise']}\n" if settings.get("premise") else "",
            style=f"Тон и допустимое содержание: {settings['style']}\n" if settings.get("style") else "",
            narration=style_text(settings),
            length=LENGTHS.get(settings.get("narration_length", "medium"), LENGTHS["medium"]),
        )
        fired = repo.tick_clocks(conn, cid, number)     # once per chapter, safe to repeat
        facts = "\n".join(f"- {f['text']}" for f in repo.list_facts(conn, cid, "established", limit=30)) or "(пока нет)"
        prev_round = ctx.get("previous_round_id")
        stall = ("\nВНИМАНИЕ: последние раунды персонажи в основном повторяли одни и те же действия. "
                 "Эта глава обязана ввести сильный поворот или вмешательство NPC.\n") if self._stagnating(prev_round) else ""
        base_user = (
            f"Раунд {number}.\nУчастники (общеизвестное):\n{cast}\n\n"
            f"Внутренний мир участников (НЕ озвучивать в главе, пока персонаж сам не раскроет вслух):\n{inner}\n\n"
            f"NPC (ты ведёшь их сам):\n{self._npc_block(npcs)}\n\n"
            f"Твои тайные заметки (игроки их не видят): "
            f"{notes or '(пусто: придумай завязку и тайную сюжетную линию)'}\n\n"
            f"Часы угроз (тикают сами, игроки о них не знают, пока ты не намекнёшь событиями):\n"
            f"{self._clock_block(cid, number, fired)}\n\n"
            f"Установленные факты (не противоречь им):\n{facts}\n\n"
            f"Краткое содержание книги до сих пор: {summary or '(книга только начинается)'}\n\n"
            f"Последние главы книги:\n{previous}\n\n"
            f"Протокол прошлого раунда (что делали персонажи):\n{self._protocol(prev_round)}\n\n"
            f"Итоги споров прошлого раунда:\n{self._conflict_facts(prev_round)}\n{stall}\n"
            + ("Это первый раунд: напиши вступительную главу, представь героев и сцену."
               if number == 1 else "Напиши следующую главу.")
        )
        error = None
        fallback = ""
        best: GMReply | None = None
        for attempt in (0, 1):
            user = base_user + (f"\n\nПрошлый ответ не подошёл: {error}." if error else "")
            raw = self.router.complete(
                role=self.role, system=system, messages=[Message("user", user)],
                operation_id=f"gm:narrate:c{cid}:r{rid}:a{attempt}",
                campaign_id=cid, round_id=rid, json_mode=True,
            )
            try:
                reply = parse_gm_full(raw)
            except ValueError as e:
                error, fallback = f"{e}. Верни JSON с полем scene", raw.strip()
                continue
            best = reply
            if not reply.changes and attempt == 0:     # a chapter must change the world: one more try
                error = "поле changes пустое: перечисли 1-3 конкретных изменения мира в этой главе"
                continue
            break
        if best is None:
            # The model never produced JSON: better to show its text as the chapter than to stop the game.
            return fallback
        if best.notes:
            repo.set_world(conn, cid, NOTES_KEY, best.notes)
        if best.summary:
            repo.set_world(conn, cid, SUMMARY_KEY, best.summary)
        self._apply_npcs(cid, best)
        self._apply_world(cid, rid, number, best)
        return best.scene
