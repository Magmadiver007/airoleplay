import json

from roleplay.db import connect
from roleplay.live_demo import main


def write_config(tmp_path):
    replies = [
        json.dumps({"scene": "Над портом сгущается туман.", "notes": "тайна", "action_type": "examine",
                    "target": "тело", "post": "Осматриваю тело.", "intent": "ищу знак", "changes": ["туман"]}, ensure_ascii=False),
        json.dumps({"scene": "Утро.", "changes": ["рассвет"], "action_type": "talk", "target": "стражник", "post": "Добрый вечер, служивый!"},
                   ensure_ascii=False),
        json.dumps({"scene": "День.", "changes": ["день"], "action_type": "end_turn"}),
    ]
    cfg = {"providers": {"f": {"type": "fake", "replies": replies}}, "default": {"provider": "f", "model": "m"}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    return str(path)


def test_live_demo_prints_progress_and_can_be_resumed(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--max-actions", "2"]) == 0
    first = capsys.readouterr().out
    assert "=== Глава 1 ===" in first and "Играем 1 раунд" in first and "Вызовов:" in first

    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--resume"]) == 0
    second = capsys.readouterr().out
    assert "Продолжаю кампанию" in second and "=== Глава 2 ===" in second
    assert "=== Глава 1 ===" not in second                           # earlier chapters are not replayed

    conn = connect(db)
    assert [r[0] for r in conn.execute("SELECT number FROM rounds WHERE status = 'done' ORDER BY number")] == [1, 2]
    assert conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 1
    names = {r[0] for r in conn.execute("SELECT name FROM characters")}
    assert "Пингвинни" in names


def test_live_demo_without_penguinni(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--no-penguinni", "--max-actions", "2"]) == 0
    capsys.readouterr()
    assert "Пингвинни" not in {r[0] for r in connect(db).execute("SELECT name FROM characters")}


def test_live_demo_uses_a_cast_file_with_npcs_and_survives_renaming(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    cast = {"settings": {"premise": "Остров."}, "characters": [
        {"name": "Аня", "personality": "смелая"}, {"name": "Борис", "personality": "робкий"},
        {"name": "Гостья", "personality": "живая", "is_human": True}],
        "npcs": [{"name": "Смотритель", "role": "смотритель маяка", "status": "active"}]}
    cast_file = tmp_path / "cast.json"
    cast_file.write_text(json.dumps(cast, ensure_ascii=False), encoding="utf-8")
    assert main(["--config", cfg, "--db", db, "--cast", str(cast_file), "--rounds", "1", "--max-actions", "2"]) == 0
    capsys.readouterr()
    conn = connect(db)
    assert {r[0] for r in conn.execute("SELECT name FROM npcs")} == {"Смотритель"}
    assert conn.execute("SELECT settings FROM campaigns").fetchone()[0].count("Остров.") == 1

    from roleplay.characters import main as editor
    assert editor(["--db", db, "edit", "Аня", "--name", "Анна"]) == 0          # renamed between sessions
    assert main(["--config", cfg, "--db", db, "--resume", "--rounds", "1", "--max-actions", "2"]) == 0
    out = capsys.readouterr().out
    assert "=== Глава 2 ===" in out
    assert conn.execute("SELECT COUNT(*) FROM actions WHERE character_id = (SELECT id FROM characters WHERE name = 'Анна')").fetchone()[0] > 0


def test_live_demo_reports_a_bad_cast_file(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    assert main(["--config", cfg, "--db", db, "--cast", str(tmp_path / "нет.json")]) == 2
    assert "Ошибка" in capsys.readouterr().out


def test_live_demo_warns_about_missing_prices_and_points_to_stats(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--max-actions", "2"]) == 0
    out = capsys.readouterr().out
    assert "не заданы цены (prices_per_1m) для f/m" in out and "python -m roleplay.stats --db" in out
    from roleplay.stats import main as stats_main
    assert stats_main(["--db", db]) == 0
    report = capsys.readouterr().out
    assert "Кампания 1: раундов 1" in report and "Часы угроз: Приказ сверху" in report


# ---- playing a character yourself in the terminal ---------------------------------------------------
def scripted_keyboard(monkeypatch, lines, then="end"):
    it = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it, then))


def test_play_a_character_in_the_terminal(tmp_path, capsys, monkeypatch):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    scripted_keyboard(monkeypatch, ["/who", "абракадабра", "examine тело: Смотрю на тело."])
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--max-actions", "3", "--play", "Пингвинни"]) == 0
    out = capsys.readouterr().out
    assert "=== Глава 1 ===" in out and "Не понял" in out and "ходят остальные" in out and "Подсказка" in out
    conn = connect(db)
    mine = conn.execute("SELECT action_type, target, post, status FROM actions WHERE character_id ="
                        " (SELECT id FROM characters WHERE name = 'Пингвинни') AND action_type = 'examine'").fetchone()
    assert tuple(mine) == ("examine", "тело", "Смотрю на тело.", "accepted")


def test_play_marks_the_character_human_and_quit_saves_the_game(tmp_path, capsys, monkeypatch):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    scripted_keyboard(monkeypatch, ["/quit"])
    assert main(["--config", cfg, "--db", db, "--rounds", "2", "--max-actions", "2", "--play", "элиан"]) == 0
    out = capsys.readouterr().out
    assert "теперь «человек»" in out and "Игра сохранена" in out
    conn = connect(db)
    assert conn.execute("SELECT is_human FROM characters WHERE name = 'Элиан'").fetchone()[0] == 1
    # later the same game continues without a keyboard: the AI stand-in plays the human characters
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--resume", "--max-actions", "2"]) == 0
    capsys.readouterr()
    assert conn.execute("SELECT COUNT(*) FROM rounds WHERE status = 'done'").fetchone()[0] >= 1


def test_play_unknown_character(tmp_path, capsys):
    cfg, db = write_config(tmp_path), str(tmp_path / "live.db")
    assert main(["--config", cfg, "--db", db, "--rounds", "1", "--play", "Никто"]) == 2
    assert "Нет активного персонажа «Никто»" in capsys.readouterr().out
