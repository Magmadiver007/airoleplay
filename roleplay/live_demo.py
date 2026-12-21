"""Play a few rounds with real models from the config.

    python -m roleplay.live_demo --config roleplay.config.json --rounds 2
"""
from __future__ import annotations

import argparse

from .agents import GameMaster
from .cast import CAST, PENGUINNI
from .ai import ConfigError, build_router, load_config
from .ai.diagnostics import check_ref, hint_for
from .db import connect, repo
from .engine import HumanDriver, ModelDecider, RoundEngine

PREMISE = (
    "Портовый город Вельмор, ночь после дождя. У таверны «Ржавый якорь» нашли мёртвого посыльного "
    "с необычной татуировкой на руке. Стража оцепила улицу."
)
STYLE = (
    "Приключенческая детективная драма в тоне фэнтези. Конфликты персонажей острые, но без грубой "
    "брани, оскорблений по полу и открытых угроз расправой."
)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--db", default="live_demo.db")
    ap.add_argument("--narration-style", default="book",
                    help="book, noir, chronicle, epic, fairytale or any free description")
    ap.add_argument("--narration-length", default="medium", choices=["short", "medium", "long"])
    ap.add_argument("--no-penguinni", action="store_true", help="play without the human stand-in")
    args = ap.parse_args()

    conn = connect(args.db)
    cid = repo.create_campaign(conn, "Live demo", {
        "ap_per_round": 3, "max_calls_per_round": 40, "max_slots_per_round": 24,
        "max_actions_per_round": 5, "premise": PREMISE, "style": STYLE,
        "narration_style": args.narration_style, "narration_length": args.narration_length,
    })
    ids = [repo.add_character(conn, cid, **c) for c in CAST]
    penguinni = None if args.no_penguinni else repo.add_character(conn, cid, **PENGUINNI)
    try:
        router = build_router(conn, load_config(args.config), campaign_id=cid)
    except (OSError, ConfigError) as e:
        print(f"Ошибка конфигурации: {e}")
        return 2

    ok, text, secs = check_ref(router, router.default, timeout=20)
    if not ok:
        print(f"Модель по умолчанию не отвечает ({secs:.0f} с): {text}")
        hint = hint_for(text)
        if hint:
            print(f"Подсказка: {hint}")
        return 3

    decider = ModelDecider(router)
    engine = RoundEngine(conn, {i: decider for i in ids}, narrator=GameMaster(router))
    # Penguinni is a "human": the engine waits for her via submit_action, an AI plays her here.
    driver = HumanDriver(engine, {penguinni: decider} if penguinni else {})
    shown = 0
    try:
        for _ in range(args.rounds):
            _, status = driver.play_round(cid)
            for p in repo.feed(conn, cid)[shown:]:
                if p["is_chapter"]:
                    print(f"\n=== Глава {p['round_number']} ===\n{p['body']}\n")
                else:
                    print(f"[R{p['round_number']}] {p['author']}: {p['body']}\n")
            shown = len(repo.feed(conn, cid))
            if status != "done":
                print(f"Игра остановилась: {status}. {engine.last_error}")
                break
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")

    notes = conn.execute(
        "SELECT note, COUNT(*) n FROM actions WHERE note != '' GROUP BY note ORDER BY n DESC LIMIT 5"
    ).fetchall()
    if notes:
        print("Проблемы по ходу игры:")
        for r in notes:
            print(f"  {r['n']}x {r['note'][:200]}")
    total = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), COALESCE(SUM(cost),0),"
        " COALESCE(SUM(1 - cost_known), 0) FROM llm_requests WHERE status = 'ok'"
    ).fetchone()
    cost = f"{total[3]:.4f} USD" if not total[4] else (
        f"неизвестна: для {total[4]} вызовов не заданы цены (prices_per_1m); известная часть {total[3]:.4f} USD")
    print(f"Вызовов: {total[0]}, токенов: {total[1]} вх. / {total[2]} исх., стоимость: {cost}")
    failed = conn.execute("SELECT COUNT(*) FROM llm_requests WHERE status = 'error'").fetchone()[0]
    if failed:
        print(f"Неудачных обращений к моделям: {failed} (повторы учтены в бюджете)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
