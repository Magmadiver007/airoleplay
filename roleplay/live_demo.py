"""Play a few rounds with real models from the config.

    python -m roleplay.live_demo --config roleplay.config.json --rounds 2
"""
from __future__ import annotations

import argparse

from .ai import ConfigError, build_router, load_config
from .db import connect, repo
from .engine import ModelDecider, RoundEngine

SCENE = (
    "Дождь стих. На мостовой у таверны лежит мёртвый посыльный, на его руке странная татуировка. "
    "Стража оцепила улицу, но не пускает любопытных."
)

CAST = [
    dict(name="Элиан", personality="осторожный и наблюдательный, не доверяет чужакам",
         speech_style="говорит спокойно, взвешивая слова", goals="выяснить, что означает татуировка",
         bio="Бывший писарь городской гильдии.", secrets="Узнал знак: он принадлежит его старой гильдии."),
    dict(name="Рэн", personality="вспыльчивый, прямолинейный, любит риск",
         speech_style="резко, коротко, с иронией", goals="найти заработок на этом происшествии",
         bio="Наёмник без постоянного нанимателя.", secrets="Должен деньги местному ростовщику."),
    dict(name="Мира", personality="любопытная, дружелюбная, болтливая",
         speech_style="живо, с вопросами и восклицаниями", goals="узнать, кто этот посыльный",
         bio="Помощница травника.", secrets="Видела посыльного накануне, и он был напуган."),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--db", default="live_demo.db")
    args = ap.parse_args()

    conn = connect(args.db)
    cid = repo.create_campaign(conn, "Live demo", {
        "ap_per_round": 3, "max_calls_per_round": 30, "max_slots_per_round": 20,
    })
    ids = [repo.add_character(conn, cid, **c) for c in CAST]
    try:
        router = build_router(conn, load_config(args.config), campaign_id=cid)
    except (OSError, ConfigError) as e:
        print(f"Ошибка конфигурации: {e}")
        return 2

    decider = ModelDecider(router)
    engine = RoundEngine(conn, {i: decider for i in ids}, narrator=lambda ctx: SCENE)
    shown = 0
    for _ in range(args.rounds):
        _, status = engine.play_round(cid)
        for p in repo.feed(conn, cid)[shown:]:
            print(f"[R{p['round_number']}] {p['author']}: {p['body']}\n")
        shown = len(repo.feed(conn, cid))
        if status != "done":
            print(f"Игра остановилась: {status}")
            break

    notes = conn.execute(
        "SELECT note, COUNT(*) n FROM actions WHERE note != '' GROUP BY note ORDER BY n DESC LIMIT 5"
    ).fetchall()
    if notes:
        print("Проблемы по ходу игры:")
        for r in notes:
            print(f"  {r['n']}x {r['note'][:200]}")
    total = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), COALESCE(SUM(cost),0)"
        " FROM llm_requests WHERE status = 'ok'"
    ).fetchone()
    print(f"Вызовов: {total[0]}, токенов: {total[1]} вх. / {total[2]} исх., стоимость: {total[3]:.4f} USD")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
