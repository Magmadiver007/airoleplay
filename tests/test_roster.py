import json

import pytest

from roleplay.cast import default_roster
from roleplay.characters import main
from roleplay.db import connect, repo
from roleplay.roster import RosterError, add_to_campaign, export_roster, find_by_name, load_roster, save_roster


@pytest.fixture
def game(tmp_path):
    path = str(tmp_path / "game.db")
    conn = connect(path)
    cid = repo.create_campaign(conn, "К", {"premise": "Вельмор."})
    roster = default_roster()
    add_to_campaign(conn, cid, roster["characters"], roster["npcs"])
    return path, conn, cid


def run(path, *args):
    return main(["--db", path, *args])


# ---- cast files -------------------------------------------------------------------------------
def test_default_roster_has_characters_npcs_and_a_human():
    roster = default_roster()
    assert {c["name"] for c in roster["characters"]} == {"Элиан", "Рэн", "Мира", "Пингвинни"}
    assert [c for c in roster["characters"] if c.get("is_human")][0]["name"] == "Пингвинни"
    assert {n["name"] for n in roster["npcs"]} >= {"Бартоломью Грим", "Орн Калдер", "Человек в плаще"}
    assert next(n for n in roster["npcs"] if n["name"] == "Человек в плаще")["status"] == "hidden"


def test_roster_roundtrip_through_a_file(game, tmp_path):
    path, conn, cid = game
    out = str(tmp_path / "cast.json")
    save_roster(out, export_roster(conn, cid))
    loaded = load_roster(out)
    assert len(loaded["characters"]) == 4 and len(loaded["npcs"]) == 3 and loaded["settings"]["premise"] == "Вельмор."
    conn2 = connect(str(tmp_path / "other.db"))
    cid2 = repo.create_campaign(conn2, "Другая")
    assert len(add_to_campaign(conn2, cid2, loaded["characters"], loaded["npcs"])["added"]) == 7
    assert add_to_campaign(conn2, cid2, loaded["characters"], loaded["npcs"])["added"] == []   # nothing is duplicated


@pytest.mark.parametrize("data, message", [
    ("не json", "не удалось прочитать"),
    ('[1]', "JSON-объектом"),
    ('{"characters": [{"personality": "x"}]}', "должно быть имя"),
    ('{"characters": [{"name": "А", "colour": "red"}]}', "неизвестные поля"),
    ('{"npcs": [{"name": "Н", "age": 3}]}', "неизвестные поля"),
])
def test_bad_cast_files_are_explained(tmp_path, data, message):
    path = tmp_path / "bad.json"
    path.write_text(data, encoding="utf-8")
    with pytest.raises(RosterError, match=message):
        load_roster(str(path))


def test_find_by_name_matches_characters_names_and_npc_aliases(game):
    path, conn, cid = game
    assert find_by_name(conn, cid, "элиан")[0] == "character"
    assert find_by_name(conn, cid, "Трактирщик")[1]["name"] == "Бартоломью Грим"
    with pytest.raises(RosterError, match="нет персонажа"):
        find_by_name(conn, cid, "Никто")


# ---- the editor ---------------------------------------------------------------------------------
def test_list_and_show(game, capsys):
    path, *_ = game
    assert run(path, "list") == 0
    out = capsys.readouterr().out
    assert "Элиан (ИИ)" in out and "Пингвинни (человек)" in out and "Орн Калдер [active]" in out
    assert run(path, "show", "Орн Калдер") == 0
    assert "приказ сверху" in capsys.readouterr().out


def test_edit_character_fields_and_human_flag(game, capsys):
    path, conn, cid = game
    assert run(path, "edit", "Рэн", "--personality", "спокойный наёмник", "--secrets", "новый секрет", "--human") == 0
    ren = find_by_name(connect(path), cid, "Рэн")[1]
    assert ren["personality"] == "спокойный наёмник" and ren["secrets"] == "новый секрет" and ren["is_human"] == 1
    assert run(path, "edit", "Рэн", "--ai") == 0
    assert find_by_name(connect(path), cid, "Рэн")[1]["is_human"] == 0


def test_rename_and_protection_from_duplicates(game, capsys):
    path, conn, cid = game
    assert run(path, "edit", "Мира", "--name", "Мирра") == 0
    assert find_by_name(connect(path), cid, "Мирра")[0] == "character"
    assert run(path, "edit", "Элиан", "--name", "мирра") == 1
    assert "уже занято" in capsys.readouterr().out


def test_edit_npc_and_field_checks(game, capsys):
    path, conn, cid = game
    assert run(path, "edit", "трактирщик", "--goals", "сбежать из города", "--status", "hidden") == 0
    grim = find_by_name(connect(path), cid, "Бартоломью Грим")[1]
    assert grim["goals"] == "сбежать из города" and grim["status"] == "hidden"
    assert run(path, "edit", "Элиан", "--role", "стражник") == 1                     # NPC-only field
    assert "нельзя менять" in capsys.readouterr().out
    assert run(path, "edit", "Орн Калдер", "--status", "сбежал") == 1                 # invalid status
    assert run(path, "edit", "Орн Калдер", "--human") == 1
    assert run(path, "edit", "Орн Калдер") == 1                                        # nothing to change


def test_add_remove_and_npc_add(game, capsys):
    path, conn, cid = game
    assert run(path, "add", "--name", "Вера", "--personality", "строгая", "--human") == 0
    vera = find_by_name(connect(path), cid, "Вера")[1]
    assert vera["is_human"] == 1 and vera["personality"] == "строгая"
    assert run(path, "add", "--name", "вера") == 1                                     # duplicate name
    assert run(path, "npc-add", "--name", "Старуха Ильма", "--role", "гадалка", "--hidden", "--aliases", "гадалка") == 0
    assert find_by_name(connect(path), cid, "гадалка")[1]["status"] == "hidden"
    assert run(path, "remove", "Рэн") == 0 and run(path, "remove", "Орн Калдер") == 0
    c2 = connect(path)
    assert [c["name"] for c in repo.list_characters(c2, cid)].count("Рэн") == 0          # out of the game
    assert find_by_name(c2, cid, "Рэн")[1]["active"] == 0                                # but history stays
    assert find_by_name(c2, cid, "Орн Калдер")[1]["status"] == "gone"


def test_export_import_and_errors(game, tmp_path, capsys):
    path, *_ = game
    out = str(tmp_path / "cast.json")
    assert run(path, "export", out) == 0
    assert run(path, "import", out) == 0
    assert "Добавлено: ничего" in capsys.readouterr().out.splitlines()[-1]
    assert run(path, "import", str(tmp_path / "нет.json")) == 1
    empty = str(tmp_path / "empty.db")
    connect(empty)
    assert run(empty, "list") == 2


# ---- clocks in the cast and the editor -----------------------------------------------------------------
def test_default_roster_has_a_clock_and_it_roundtrips(game, tmp_path):
    path, conn, cid = game
    assert default_roster()["clocks"][0]["name"] == "Приказ сверху"
    add_to_campaign(conn, cid, [], [], default_roster()["clocks"])
    assert [c["name"] for c in repo.list_clocks(conn, cid)] == ["Приказ сверху"]
    out = str(tmp_path / "cast.json")
    save_roster(out, export_roster(conn, cid))
    assert load_roster(out)["clocks"][0]["rounds"] == 6


def test_clock_commands(game, capsys):
    path, conn, cid = game
    assert run(path, "clock-add", "--name", "Шторм", "--rounds", "4", "--consequence", "Порт закрыт") == 0
    assert run(path, "clock-add", "--name", "шторм", "--rounds", "2") == 1                   # duplicate
    assert run(path, "list") == 0
    assert "Шторм (осталось раундов: 4): Порт закрыт" in capsys.readouterr().out
    assert run(path, "clock-stop", "Шторм") == 0 and run(path, "clock-stop", "Нет") == 1
    assert repo.list_clocks(connect(path), cid)[0]["status"] == "stopped"


def test_bad_clock_in_a_cast_file(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"clocks": [{"name": "К", "days": 3}]}), encoding="utf-8")
    with pytest.raises(RosterError, match="неизвестные поля"):
        load_roster(str(p))
