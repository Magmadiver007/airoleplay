"""Adapter that turns a character into a decider backed by the model router.

A character sees only what it may know: its own sheet, the posts visible to it,
and its own recent actions. The full memory system comes in step 5 of SPEC.md.
"""
from __future__ import annotations

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo
from .engine import DecisionRequest

_FORMAT = """Ответь ТОЛЬКО одним JSON-объектом без пояснений:
{"action_type": "...", "target": "...", "post": "то, что видно и слышно окружающим", "intent": "твои мысли и цель, их никто не видит", "private": false}
Допустимые значения action_type (ровно одно из них):
- talk: заговорить с персонажем или NPC (target обязателен)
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
            "Правила: пиши от первого лица и в своей манере; знаешь только то, что написано в главах и в событиях раунда; "
            "действуй ради своих целей; не повторяй свои прошлые реплики, а если сказать или сделать "
            f"нечего, выбери end_turn.\n\n{_FORMAT}"
        )
        story = "\n\n".join(
            f"[Глава {c['round_number']}] {c['body']}" for c in repo.chapters(conn, req.campaign_id, self.chapters)
        ) or "(история только начинается)"
        events = repo.round_posts(conn, req.campaign_id, req.round_id, req.character_id, self.recent_posts)
        happening = "\n".join(f"[{p['author']}] {p['body']}" for p in events) or "(пока ничего не произошло)"
        user = (
            f"Раунд {req.round_number}. Осталось очков действий: {req.ap_left}.\n\n"
            f"История до сих пор (главы мастера):\n{story}\n\n"
            f"События этого раунда:\n{happening}\n\n"
            f"Твои действия в этом раунде:\n{self._own_actions(req)}\n\nВыбери действие."
        )
        if req.last_error:
            user += f"\n\nПрошлый ответ не подошёл: {req.last_error}. Исправь."
        return self.router.complete(
            role=self.role, system=system, messages=[Message("user", user)],
            operation_id=f"decide:c{req.campaign_id}:r{req.round_id}:s{req.slot}:a{req.attempt}",
            campaign_id=req.campaign_id, round_id=req.round_id,
            character_id=req.character_id, json_mode=True,
        )
