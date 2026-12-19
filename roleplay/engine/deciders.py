"""Adapter that turns a character into a decider backed by the model router.

Minimal context for now; the full context builder (memory, knowledge,
relationships) comes in step 5 of SPEC.md.
"""
from __future__ import annotations

from ..ai.base import Message
from ..ai.router import ModelRouter
from ..db import repo
from .engine import DecisionRequest

_FORMAT = (
    'Ответь ТОЛЬКО одним JSON-объектом без пояснений: '
    '{"action_type": "talk|examine|explore|move|use|complex|wait|end_turn", '
    '"target": "...", "post": "текст поста от первого лица", "intent": "цель в одной фразе"}. '
    "Стоимость действий определяет игра, не ты. Когда нечего делать, выбери end_turn."
)


class ModelDecider:
    def __init__(self, router: ModelRouter, role: str = "character", recent_posts: int = 10):
        self.router = router
        self.role = role
        self.recent_posts = recent_posts

    def __call__(self, req: DecisionRequest) -> str:
        conn = self.router.conn
        c = repo.get_character(conn, req.character_id)
        system = (
            f"Ты персонаж ролевой игры: {c['name']}.\n"
            f"Биография: {c['bio']}\nХарактер: {c['personality']}\n"
            f"Манера речи: {c['speech_style']}\nЦели: {c['goals']}\nСекреты: {c['secrets']}\n\n{_FORMAT}"
        )
        feed = repo.feed(conn, req.campaign_id, limit=self.recent_posts)
        history = "\n".join(f"[{p['author']}] {p['body']}" for p in feed) or "(пока пусто)"
        user = f"Раунд {req.round_number}. Осталось очков действий: {req.ap_left}.\n\nПоследние посты:\n{history}\n\nВыбери действие."
        if req.last_error:
            user += f"\n\nПрошлый ответ был некорректным: {req.last_error}. Исправь формат."
        return self.router.complete(
            role=self.role, system=system, messages=[Message("user", user)],
            operation_id=f"decide:c{req.campaign_id}:r{req.round_id}:s{req.slot}:a{req.attempt}",
            campaign_id=req.campaign_id, round_id=req.round_id,
            character_id=req.character_id, json_mode=True,
        )
