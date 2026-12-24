import sqlite3
from datetime import datetime, timedelta

import pytest

from roleplay.backup import BackupError, list_backups, main, make_backup, restore_backup
from roleplay.db import connect, repo


@pytest.fixture
def game(tmp_path):
    path = str(tmp_path / "main.db")
    conn = connect(path)
    cid = repo.create_campaign(conn, "К")
    repo.add_character(conn, cid, "Ана", personality="смелая")
    return path, conn, cid, tmp_path


def names(path):
    return [r[0] for r in sqlite3.connect(path).execute("SELECT name FROM characters ORDER BY id")]


def test_backup_is_consistent_even_while_the_game_connection_is_open(game):
    path, conn, cid, tmp = game
    with conn:
        repo.add_character(conn, cid, "Борис")      # uncommitted-looking data lives in the WAL, not in the main file
    target = make_backup(path, str(tmp / "backups"), now=datetime(2026, 12, 24, 3, 15))
    assert target.name == "main_20261224_031500.db" and names(str(target)) == ["Ана", "Борис"]


def test_backups_are_pruned_to_the_newest(game):
    path, conn, cid, tmp = game
    start = datetime(2026, 12, 24, 3, 0)
    for i in range(5):
        make_backup(path, str(tmp / "b"), keep=3, now=start + timedelta(minutes=i))
    kept = [p.name for p in list_backups(str(tmp / "b"))]
    assert kept == ["main_20261224_030200.db", "main_20261224_030300.db", "main_20261224_030400.db"]


def test_backup_errors(game):
    path, conn, cid, tmp = game
    with pytest.raises(BackupError, match="нет файла базы"):
        make_backup(str(tmp / "нет.db"), str(tmp / "b"))
    now = datetime(2026, 12, 24, 3, 0)
    make_backup(path, str(tmp / "b"), now=now)
    with pytest.raises(BackupError, match="уже есть"):
        make_backup(path, str(tmp / "b"), now=now)


def test_restore_needs_force_and_keeps_the_old_version(game):
    path, conn, cid, tmp = game
    saved = make_backup(path, str(tmp / "b"), now=datetime(2026, 12, 24, 3, 0))
    with conn:
        repo.add_character(conn, cid, "Борис")
    conn.close()
    with pytest.raises(BackupError, match="--force"):
        restore_backup(str(saved), path)
    safety = restore_backup(str(saved), path, force=True, now=datetime(2026, 12, 24, 4, 0))
    assert names(path) == ["Ана"]                                    # rolled back
    assert safety.name == "main.db.before-restore-20261224_040000" and names(str(safety)) == ["Ана", "Борис"]


def test_restore_into_a_new_place_and_bad_files(game):
    path, conn, cid, tmp = game
    saved = make_backup(path, str(tmp / "b"), now=datetime(2026, 12, 24, 3, 0))
    assert restore_backup(str(saved), str(tmp / "new" / "copy.db")) is None and names(str(tmp / "new" / "copy.db")) == ["Ана"]
    broken = tmp / "broken.db"
    broken.write_text("это не база")
    with pytest.raises(BackupError, match="повреждена"):
        restore_backup(str(broken), str(tmp / "x.db"))


def test_command_line(game, capsys):
    path, conn, cid, tmp = game
    assert main(["backup", "--db", path, "--to", str(tmp / "b"), "--keep", "2"]) == 0
    assert "Готово:" in capsys.readouterr().out
    assert main(["list", "--to", str(tmp / "b")]) == 0 and "main_" in capsys.readouterr().out
    assert main(["backup", "--db", str(tmp / "нет.db"), "--to", str(tmp / "b")]) == 1
    assert "Ошибка" in capsys.readouterr().out
    assert main(["restore", str(tmp / "b" / "нет.db"), "--db", path]) == 1
