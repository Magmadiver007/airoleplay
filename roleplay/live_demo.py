"""Play a few rounds with real models from the config.

    python -m roleplay.live_demo --config roleplay.config.json --rounds 2
    python -m roleplay.live_demo --config roleplay.config.json --rounds 2 --resume   # continue the last game
"""
from __future__ import annotations

import argparse
import sys

from .agents import GameMaster
from .cast import default_roster
from .ai import ConfigError, build_router, load_config
from .ai.diagnostics import check_ref, hint_for
from .db import connect, repo
from .engine import HumanDriver, ModelDecider, RoundEngine
from .roster import RosterError, add_to_campaign, load_roster
from .play import QuitGame, TerminalPlayer
from .runtime import install_sigterm_handler
from .watch import FeedWatcher

def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)   # show progress immediately
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--db", default="live_demo.db")
    ap.add_argument("--narration-style", default="book",
                    help="book, noir, chronicle, epic, fairytale or any free description")
    ap.add_argument("--narration-length", default="medium", choices=["short", "medium", "long"])
    ap.add_argument("--no-penguinni", action="store_true", help="play without the human stand-in (characters marked human)")
    ap.add_argument("--cast", help="JSON file with the cast: characters, NPCs, settings (see cast.example.json)")
    ap.add_argument("--max-actions", type=int, default=3,
                    help="actions per character per round; every action is one model call")
    ap.add_argument("--resume", action="store_true", help="continue the last campaign in the database")
    ap.add_argument("--play", metavar="NAME", help="play this character yourself in the terminal")
    args = ap.parse_args(argv)

    install_sigterm_handler()   # docker stop / DSM restart end the game as tidily as Ctrl+C
    conn = connect(args.db)
    last = conn.execute("SELECT id FROM campaigns ORDER BY id DESC LIMIT 1").fetchone()
    if args.resume and last:
        cid = last["id"]
        print(f"Продолжаю кампанию {cid} из {args.db}")
    else:
        try:
            roster = load_roster(args.cast) if args.cast else default_roster()
        except RosterError as e:
            print(f"Ошибка: {e}")
            return 2
        characters = [c for c in roster["characters"] if not (args.no_penguinni and c.get("is_human"))]
        cid = repo.create_campaign(conn, "Live demo", {
            "ap_per_round": 3, "max_calls_per_round": 60, "max_slots_per_round": 30,
            "max_actions_per_round": args.max_actions,
            "narration_style": args.narration_style, "narration_length": args.narration_length,
            **roster["settings"],
        })
        add_to_campaign(conn, cid, characters, roster["npcs"], roster["clocks"])
    me = None
    if args.play:
        me = next((c for c in repo.list_characters(conn, cid) if c["name"].casefold() == args.play.strip().casefold()), None)
        if me is None:
            print(f"Нет активного персонажа «{args.play}». Список: python -m roleplay.characters --db {args.db} list")
            return 2
        if not me["is_human"]:
            repo.update_character(conn, me["id"], is_human=True)   # the engine waits for a human character
            print(f"{me['name']} теперь «человек»: вы играете сами. Вернуть ИИ: python -m roleplay.characters "
                  f"--db {args.db} edit {me['name']} --ai")
    everyone = repo.list_characters(conn, cid)   # active characters, whatever their names are
    ids = [c["id"] for c in everyone if not c["is_human"]]
    humans = [c["id"] for c in everyone if c["is_human"]]
    try:
        router = build_router(conn, load_config(args.config), campaign_id=cid)
    except (OSError, ConfigError) as e:
        print(f"Ошибка конфигурации: {e}")
        return 2

    used = {router.default, *router.roles.values(), *router.personal.values()}
    unpriced = sorted(f"{r.provider}/{r.model}" for r in used if (r.provider, r.model) not in router.prices)
    if unpriced:
        print("Внимание: не заданы цены (prices_per_1m) для " + ", ".join(unpriced) +
              ". Стоимость прогона будет неизвестна; для бесплатного тарифа впишите [0, 0].", flush=True)
    ok, text, secs = check_ref(router, router.default, timeout=20)
    if not ok:
        print(f"Модель по умолчанию не отвечает ({secs:.0f} с): {text}")
        hint = hint_for(text)
        if hint:
            print(f"Подсказка: {hint}")
        return 3

    decider = ModelDecider(router)
    engine = RoundEngine(conn, {i: decider for i in ids}, narrator=GameMaster(router))
    # "Humans" (like Пингвинни): the engine waits for them via submit_action, an AI plays them here.
    players = {h: decider for h in humans}
    if me is not None:
        players[me["id"]] = TerminalPlayer(conn, me["id"])   # a person answers for this one
    driver = HumanDriver(engine, players)
    # In play mode the player sees only what the character may see, so the full-feed watcher stays off.
    watcher = FeedWatcher(args.db, cid).start() if args.db != ":memory:" and me is None else None
    print(f"Играем {args.rounds} раунд(а). Каждое действие это обращение к модели, это может занять несколько минут.",
          flush=True)
    try:
        for _ in range(args.rounds):
            _, status = driver.play_round(cid)
            if status != "done":
                print(f"Игра остановилась: {status}. {engine.last_error}")
                break
    except QuitGame:
        print("\nИгра сохранена. Продолжить: --resume (можно с --play тем же персонажем).")
    except KeyboardInterrupt:
        print(f"\nПрервано пользователем. Состояние сохранено, продолжить: --resume")
    finally:
        if watcher:
            watcher.stop()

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
    errors = conn.execute(
        "SELECT error, COUNT(*) n FROM llm_requests WHERE campaign_id = ? AND status = 'error'"
        " GROUP BY error ORDER BY n DESC LIMIT 5", (cid,)).fetchall()
    if errors:
        print("Неудачные обращения к моделям (повторы учтены в бюджете):")
        for r in errors:
            print(f"  {r['n']}x {str(r['error'])[:160]}")
    print(f"Подробный отчёт по раундам: python -m roleplay.stats --db {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
