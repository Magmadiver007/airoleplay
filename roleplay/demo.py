"""Offline demo: 3 characters, 2 fake providers, 3 rounds. No API keys needed.

    python -m roleplay.demo
"""
from __future__ import annotations

import json

from .ai import FakeProvider, ModelRef, ModelRouter
from .db import connect, repo
from .engine import ModelDecider, RoundEngine


def reply(action_type, target="", post=""):
    return json.dumps({"action_type": action_type, "target": target, "post": post, "intent": ""},
                      ensure_ascii=False)


def main() -> None:
    conn = connect(":memory:")
    cid = repo.create_campaign(conn, "Демо", {"ap_per_round": 3, "seed": 1})
    elian = repo.add_character(conn, cid, "Элиан", personality="осторожный")
    ren = repo.add_character(conn, cid, "Рэн", personality="вспыльчивый")
    mira = repo.add_character(conn, cid, "Мира", personality="любопытная")

    provider_a = FakeProvider.cycle([
        reply("examine", "татуировка", "Я склоняюсь над телом и изучаю татуировку."),
        reply("talk", "Рэн", "Рэн, ты видел такой знак раньше?"),
        reply("talk", "Рэн", "Не торопись с выводами."),
        reply("end_turn"),
    ], name="provider_a")
    provider_b = FakeProvider.cycle([
        reply("talk", "стражник", "Кто нашёл тело? И почему улицу перекрыли только сейчас?"),
        reply("use", "письмо", "Я быстро вытаскиваю письмо из кармана погибшего."),
        reply("end_turn"),
    ], name="provider_b")

    router = ModelRouter(
        conn, {"provider_a": provider_a, "provider_b": provider_b}, ModelRef("provider_a", "model-a"),
        personal={ren: ModelRef("provider_b", "model-b"), mira: ModelRef("provider_b", "model-b")},
    )
    decider = ModelDecider(router)
    engine = RoundEngine(
        conn, {elian: decider, ren: decider, mira: decider},
        narrator=lambda ctx: f"Раунд {ctx['round_number']}. Дождь стих, на мостовой лежит посыльный.",
    )
    for _ in range(3):
        round_id, status = engine.play_round(cid)
        for c in engine.pending_conflicts(round_id):
            engine.resolve_conflict(c["id"], "Письмо достаётся тому, кто схватил его первым.")

    for p in repo.feed(conn, cid):
        print(f"[R{p['round_number']}] {p['author']}: {p['body']}")
    calls = conn.execute("SELECT provider, COUNT(*) FROM llm_requests GROUP BY provider").fetchall()
    print("\nВызовы моделей:", {r[0]: r[1] for r in calls})


if __name__ == "__main__":
    main()
