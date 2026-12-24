"""Adapter that turns a character into a decider backed by the model router.

A character sees only what it may know: its own sheet, the posts visible to it,
and its own recent actions. The full memory system comes in step 5 of SPEC.md.
"""
from __future__ import annotations

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo
from ..text import overused, tokens
from .engine import DecisionRequest

_FORMAT = """Ответь ТОЛЬКО одним JSON-объектом без пояснений:
{"action_type": "...", "target": "...", "post": "то, что видно и слышно окружающим", "intent": "твои мысли и цель, их никто не видит", "private": false}
Допустимые значения action_type (ровно одно из них):
- talk: заговорить с персонажем или NPC (target обязателен: имя из списка действующих лиц; безымянным статистам пиши роль, например «стражник»)
- examine: осмотреть предмет или место (target обязателен)
- explore: исследовать локацию
- move: переместиться
- use: использовать или взять предмет (target обязателен); если за него борется другой персонаж, победитель определяется броском кубика
- complex: сложное действие
- wait: подождать
- end_turn: закончить ход
"post" это речь и видимые действия от первого лица. Мысли, чувства, воспоминания и секреты в post не пиши: другие игроки их не должны знать, им место в "intent".
"private": true делает реплику шёпотом: её услышат только адресат и мастер (только для talk).
Стоимость действий определяет игра, не ты."""

_STATUS_TEXT = {
    "accepted": "выполнено",
    "pending_gm": "итог станет известен в конце раунда",
}
_NOTE_TEXT = {
    "not_enough_ap": "не хватило очков действий",
    "lost_conflict": "проиграл спор по броску кубика",
    "duplicate_post": "отклонено как повтор",
    "duplicate_action": "отклонено: ты уже делал это в раунде",
}


class ModelDecider:
    def __init__(self, router: ModelRouter, role: str = "character", recent_posts: int = 12, chapters: int = 3):
        self.router = router
        self.role = role
        self.recent_posts = recent_posts   # posts of the current round shown to the character
        self.chapters = chapters           # last chapters of the book shown to the character

    def _own_actions(self, req: DecisionRequest) -> str:
        rows = self.router.conn.execute(
            "SELECT action_type, target, post, status, note FROM actions"
            " WHERE round_id = ? AND character_id = ? ORDER BY id DESC LIMIT 5",
            (req.round_id, req.character_id),
        ).fetchall()[::-1]
        lines = []
        for r in rows:
            result = _NOTE_TEXT.get(r["note"]) or _STATUS_TEXT.get(r["status"], r["status"])
            said = f" «{r['post'][:90]}»" if r["post"] else ""
            lines.append(f"- {r['action_type']} {r['target']}{said}: {result}")
        return "\n".join(lines) or "(в этом раунде ты ещё ничего не делал)"

    def _habits(self, req: DecisionRequest, c: dict) -> str:
        """Tell the character what it keeps repeating, based on its own recent posts."""
        conn = self.router.conn
        posts = [r["post"] for r in conn.execute(
            "SELECT a.post FROM actions a JOIN rounds r ON r.id = a.round_id WHERE r.campaign_id = ?"
            " AND a.character_id = ? AND a.post != '' ORDER BY a.id DESC LIMIT 8", (req.campaign_id, req.character_id),
        )][::-1]
        names: set[str] = set()
        for ch in repo.list_characters(conn, req.campaign_id, active_only=False):
            names |= tokens(ch["name"])
        for n in repo.list_npcs(conn, req.campaign_id):
            for nm in repo.npc_names(n):
                names |= tokens(nm)
        openings, words = overused(posts, exclude=names)
        if not openings and not words:
            return ""
        parts = []
        if openings:
            parts.append("не начинай реплики с «" + "…», «".join(openings) + "…»")
        if words:
            parts.append("слишком часто звучат слова и образы: " + ", ".join(f"«{w}»" for w in words)
                         + " (придумай другие детали или не упоминай их)")
        return "\nТы повторяешься: " + "; ".join(parts) + "."

    def _feedback(self, req: DecisionRequest) -> str:
        """How the character's actions in the previous round ended, and a warning about failing the same way again."""
        conn = self.router.conn
        cur = conn.execute("SELECT number FROM rounds WHERE id = ?", (req.round_id,)).fetchone()
        if not cur or cur["number"] < 2:
            return ""
        rows = conn.execute(
            "SELECT r.number AS number, a.action_type, a.target, a.status, a.note FROM actions a JOIN rounds r ON r.id = a.round_id"
            " WHERE r.campaign_id = ? AND a.character_id = ? AND r.number BETWEEN ? AND ?"
            " AND a.action_type NOT IN ('wait', 'end_turn') ORDER BY a.id",
            (req.campaign_id, req.character_id, cur["number"] - 3, cur["number"] - 1)).fetchall()
        last = [r for r in rows if r["number"] == cur["number"] - 1]
        if not last:
            return ""
        outcome = lambda r: ("ПРОВАЛ: проиграл спор" if r["note"] == "lost_conflict" else
                             "ПРОВАЛ: не хватило очков" if r["status"] == "rejected" else "успех")
        lines = [f"- {r['action_type']} «{r['target']}»: {outcome(r)}" for r in last]
        failures: dict[tuple[str, str], int] = {}
        for r in rows:
            if r["status"] == "rejected" and r["note"] == "lost_conflict":
                key = (r["action_type"], next(iter(sorted(tokens(r["target"]))), r["target"])[:5])
                failures[key] = failures.get(key, 0) + 1
        repeated = [f"«{t}»" for r in last if (r["status"], r["note"]) == ("rejected", "lost_conflict")
                    for (k, t) in [(r["action_type"], r["target"])]
                    if failures.get((k, next(iter(sorted(tokens(t))), t)[:5]), 0) >= 2]
        text = "Итоги твоих действий в прошлом раунде:\n" + "\n".join(lines)
        if any("ПРОВАЛ" in line for line in lines):
            text += "\nЕсли попытка провалилась, не повторяй её тем же способом: смени подход, цель или собеседника."
        if repeated:
            text += f"\nТы уже несколько раундов безуспешно добиваешься одного и того же: {', '.join(sorted(set(repeated)))}. Займись другим."
        return text + "\n\n"

    def _npc_lines(self, req: DecisionRequest) -> str:
        """NPCs the players can see: only what is visible from outside."""
        npcs = repo.list_npcs(self.router.conn, req.campaign_id, statuses=("active",))
        return "\n".join(f"- {n['name']}: {n['role']}. {n['description']}"
                         + (f" (сейчас: {n['location']})" if n["location"] else "") for n in npcs) or "(никого)"

    def __call__(self, req: DecisionRequest) -> str:
        conn = self.router.conn
        c = repo.get_character(conn, req.character_id)
        settings = repo.get_campaign(conn, req.campaign_id)["settings"]
        world = f"\nМир: {settings['premise']}" if settings.get("premise") else ""
        style = f"\nСтиль и тон игры: {settings['style']}" if settings.get("style") else ""
        system = (
            f"Ты персонаж ролевой игры: {c['name']}.{world}{style}\n"
            f"Биография: {c['bio']}\nХарактер: {c['personality']}\n"
            f"Манера речи: {c['speech_style']}\nЦели: {c['goals']}\nТвои секреты: {c['secrets']}\n\n"
            "Правила: пиши от первого лица и в своей манере; знаешь только то, что написано в главах, в кратком содержании и в событиях раунда; "
            "действуй ради своих целей; не повторяй свои прошлые реплики и не начинай их одинаково, а если сказать "
            f"или сделать нечего, выбери end_turn.\n\n{_FORMAT}"
        )
        summary = repo.get_world(conn, req.campaign_id, "story_summary")
        story = "\n\n".join(
            f"[Глава {c['round_number']}] {c['body']}" for c in repo.chapters(conn, req.campaign_id, self.chapters)
        ) or "(история только начинается)"
        events = repo.round_posts(conn, req.campaign_id, req.round_id, req.character_id, self.recent_posts)
        happening = "\n".join(f"[{p['author']}] {p['body']}" for p in events) or "(пока ничего не произошло)"
        user = (
            f"Раунд {req.round_number}. Осталось очков действий: {req.ap_left}.\n\n"
            + (f"Краткое содержание предыдущих событий: {summary}\n\n" if summary else "")
            + f"История до сих пор (главы мастера):\n{story}\n\n"
            f"Действующие лица (NPC, ты видишь только внешнее):\n{self._npc_lines(req)}\n\n"
            f"События этого раунда:\n{happening}\n\n"
            f"{self._feedback(req)}Твои действия в этом раунде:\n{self._own_actions(req)}{self._habits(req, c)}\n\nВыбери действие."
        )
        if req.last_error:
            user += f"\n\nПрошлый ответ не подошёл: {req.last_error}. Исправь."
        return self.router.complete(
            role=self.role, system=system, messages=[Message("user", user)],
            operation_id=f"decide:c{req.campaign_id}:r{req.round_id}:s{req.slot}:a{req.attempt}",
            campaign_id=req.campaign_id, round_id=req.round_id,
            character_id=req.character_id, json_mode=True,
        )
