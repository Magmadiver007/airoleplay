"""Editor of characters and NPCs in a saved game (stop the game before editing).

    python -m roleplay.characters --db live_demo.db list
    python -m roleplay.characters --db live_demo.db show Элиан
    python -m roleplay.characters --db live_demo.db edit Элиан --personality "..." --secrets "..."
    python -m roleplay.characters --db live_demo.db add --name Вера --personality "..." [--human]
    python -m roleplay.characters --db live_demo.db npc-add --name Грим --role трактирщик [--hidden]
    python -m roleplay.characters --db live_demo.db clock-add --name "Приказ сверху" --rounds 5 --consequence "..."
    python -m roleplay.characters --db live_demo.db remove Рэн
    python -m roleplay.characters --db live_demo.db export cast.json
    python -m roleplay.characters --db live_demo.db import cast.json
"""
from __future__ import annotations

import argparse
import sys

from .db import connect, repo
from .roster import RosterError, add_to_campaign, export_roster, find_by_name, load_roster, save_roster

CHAR_LABELS = {"name": "Имя", "bio": "Биография", "personality": "Характер", "speech_style": "Манера речи",
               "goals": "Цели", "secrets": "Секреты"}
NPC_LABELS = {"name": "Имя", "aliases": "Другие названия", "role": "Роль", "description": "Что видят все",
              "personality": "Характер", "speech_style": "Манера речи", "backstory": "Предыстория",
              "goals": "Цели", "secrets": "Секреты", "location": "Где находится", "status": "Статус"}
# command-line option name -> database field
EDIT_OPTIONS = {"name": "name", "bio": "bio", "personality": "personality", "speech-style": "speech_style",
                "goals": "goals", "secrets": "secrets", "aliases": "aliases", "role": "role",
                "description": "description", "backstory": "backstory", "location": "location", "status": "status"}


def _print_character(c: dict) -> None:
    kind = "человек" if c["is_human"] else "ИИ"
    print(f"Персонаж #{c['id']} ({kind}{'' if c['active'] else ', выведен из игры'})")
    for field, label in CHAR_LABELS.items():
        print(f"  {label}: {c[field]}")


def _print_npc(n: dict) -> None:
    print(f"NPC #{n['id']}")
    for field, label in NPC_LABELS.items():
        print(f"  {label}: {n[field]}")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Редактор персонажей и NPC")
    ap.add_argument("--db", default="live_demo.db")
    ap.add_argument("--campaign", type=int, help="номер кампании (по умолчанию последняя)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="показать всех персонажей и NPC")
    show = sub.add_parser("show", help="показать анкету")
    show.add_argument("name")
    edit = sub.add_parser("edit", help="изменить анкету персонажа или NPC")
    edit.add_argument("target", metavar="NAME")
    for opt in EDIT_OPTIONS:
        edit.add_argument(f"--{opt}")
    group = edit.add_mutually_exclusive_group()
    group.add_argument("--human", action="store_true", help="сделать персонажа человеком (игра ждёт его ходов)")
    group.add_argument("--ai", action="store_true", help="сделать персонажа ИИ-игроком")
    add = sub.add_parser("add", help="добавить персонажа-игрока")
    for opt in ("name", "bio", "personality", "speech-style", "goals", "secrets"):
        add.add_argument(f"--{opt}", required=(opt == "name"), default="")
    add.add_argument("--human", action="store_true")
    npc = sub.add_parser("npc-add", help="добавить NPC")
    for opt in ("name", "aliases", "role", "description", "personality", "speech-style", "backstory", "goals",
                "secrets", "location"):
        npc.add_argument(f"--{opt}", required=(opt == "name"), default="")
    npc.add_argument("--hidden", action="store_true", help="NPC существует, но игрокам ещё не показан")
    remove = sub.add_parser("remove", help="вывести персонажа из игры или NPC из сюжета (история сохраняется)")
    remove.add_argument("name")
    clock = sub.add_parser("clock-add", help="добавить часы угрозы: событие, которое случится само через N раундов")
    clock.add_argument("--name", required=True)
    clock.add_argument("--rounds", type=int, required=True)
    clock.add_argument("--consequence", default="", help="что случится, когда время выйдет")
    clock.add_argument("--description", default="")
    stop = sub.add_parser("clock-stop", help="остановить часы угрозы")
    stop.add_argument("name")
    exp = sub.add_parser("export", help="сохранить состав в JSON-файл")
    exp.add_argument("file")
    imp = sub.add_parser("import", help="добавить персонажей и NPC из JSON-файла (существующие пропускаются)")
    imp.add_argument("file")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    conn = connect(args.db)
    row = (conn.execute("SELECT id FROM campaigns WHERE id = ?", (args.campaign,)).fetchone() if args.campaign
           else conn.execute("SELECT id FROM campaigns ORDER BY id DESC LIMIT 1").fetchone())
    if row is None:
        print("В базе нет кампании. Сначала запустите игру (live_demo).")
        return 2
    cid = row["id"]
    try:
        return _run(args, conn, cid)
    except (RosterError, ValueError) as e:
        print(f"Ошибка: {e}")
        return 1


def _run(args, conn, cid: int) -> int:
    if args.command == "list":
        print(f"Кампания {cid}. Персонажи:")
        for c in repo.list_characters(conn, cid, active_only=False):
            who = "человек" if c["is_human"] else "ИИ"
            print(f"  {c['name']} ({who}{'' if c['active'] else ', выведен'}): {c['personality'][:60]}")
        print("NPC:")
        for n in repo.list_npcs(conn, cid):
            print(f"  {n['name']} [{n['status']}] {n['role']}")
        print("Часы угроз:")
        for k in repo.list_clocks(conn, cid):
            left = f"осталось раундов: {k['rounds_left']}" if k["status"] == "active" else k["status"]
            print(f"  {k['name']} ({left}): {k['consequence'][:70]}")
        return 0

    if args.command == "show":
        kind, row = find_by_name(conn, cid, args.name)
        (_print_character if kind == "character" else _print_npc)(row)
        return 0

    if args.command == "edit":
        kind, row = find_by_name(conn, cid, args.target)
        changes = {field: getattr(args, opt.replace("-", "_")) for opt, field in EDIT_OPTIONS.items()
                   if getattr(args, opt.replace("-", "_")) is not None}
        if kind == "character":
            bad = set(changes) - set(repo.CHARACTER_TEXT_FIELDS)
            if bad:
                raise RosterError(f"для персонажа-игрока нельзя менять: {', '.join(sorted(bad))}")
            if args.human or args.ai:
                changes["is_human"] = args.human
            if "name" in changes and any(c["name"].casefold() == changes["name"].casefold() and c["id"] != row["id"]
                                         for c in repo.list_characters(conn, cid, active_only=False)):
                raise RosterError(f"имя «{changes['name']}» уже занято")
            repo.update_character(conn, row["id"], **changes)
        else:
            if args.human or args.ai:
                raise RosterError("--human и --ai относятся только к персонажам-игрокам")
            repo.update_npc(conn, row["id"], **changes)
        if not changes and not (args.human or args.ai):
            raise RosterError("не указано, что менять (например --personality ...)")
        print(f"Готово: {row['name']} обновлён. Изменения подхватятся при следующем действии/главе.")
        return 0

    if args.command == "add":
        fields = {k: getattr(args, k) for k in ("name", "bio", "personality", "speech_style", "goals", "secrets")}
        if any(c["name"].casefold() == fields["name"].casefold()
               for c in repo.list_characters(conn, cid, active_only=False)):
            raise RosterError(f"персонаж «{fields['name']}» уже есть")
        repo.add_character(conn, cid, is_human=args.human, **fields)
        print(f"Добавлен персонаж {fields['name']} со следующего раунда.")
        return 0

    if args.command == "npc-add":
        fields = {k: getattr(args, k) for k in ("aliases", "role", "description", "personality", "speech_style",
                                                "backstory", "goals", "secrets", "location")}
        repo.add_npc(conn, cid, args.name, status="hidden" if args.hidden else "active", **fields)
        print(f"Добавлен NPC {args.name} ({'скрыт' if args.hidden else 'в сюжете'}).")
        return 0

    if args.command == "remove":
        kind, row = find_by_name(conn, cid, args.name)
        if kind == "character":
            repo.update_character(conn, row["id"], active=False)
        else:
            repo.update_npc(conn, row["id"], status="gone")
        print(f"{row['name']} выведен из игры (история и посты сохранены).")
        return 0

    if args.command == "clock-add":
        if repo.find_clock(conn, cid, args.name):
            raise RosterError(f"часы «{args.name}» уже есть")
        repo.add_clock(conn, cid, args.name, args.rounds, consequence=args.consequence,
                       description=args.description)
        print(f"Часы «{args.name}» запущены: через {args.rounds} раунд(ов) случится задуманное.")
        return 0

    if args.command == "clock-stop":
        clock = repo.find_clock(conn, cid, args.name)
        if not clock:
            raise RosterError(f"нет часов «{args.name}»")
        repo.update_clock(conn, clock["id"], "stop")
        print(f"Часы «{args.name}» остановлены.")
        return 0

    if args.command == "export":
        save_roster(args.file, export_roster(conn, cid))
        print(f"Состав сохранён в {args.file}")
        return 0

    if args.command == "import":
        roster = load_roster(args.file)
        out = add_to_campaign(conn, cid, roster["characters"], roster["npcs"], roster["clocks"])
        print(f"Добавлено: {', '.join(out['added']) or 'ничего'}. Пропущено (уже есть): {', '.join(out['skipped']) or 'нет'}.")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
