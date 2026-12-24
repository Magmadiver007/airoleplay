"""Consistent backups of a campaign database (safe while the game is running or was interrupted).

    python -m roleplay.backup backup  --db /data/main.db --to /backups --keep 14
    python -m roleplay.backup list    --to /backups
    python -m roleplay.backup restore /backups/main_20261224_031500.db --db /data/main.db [--force]

A plain file copy can miss the -wal/-shm files; this uses the SQLite backup API and checks the result.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path


class BackupError(RuntimeError):
    pass


def _copy_with_backup_api(src: str, dst: Path) -> None:
    s = sqlite3.connect(src)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _integrity_ok(path: Path) -> bool:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:   # not a SQLite file at all
        return False
    finally:
        conn.close()


def make_backup(db: str, dest_dir: str, keep: int | None = None, now: datetime | None = None) -> Path:
    src = Path(db)
    if not src.is_file():
        raise BackupError(f"нет файла базы: {db}")
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    target = out_dir / f"{src.stem}_{stamp}.db"
    if target.exists():
        raise BackupError(f"резервная копия уже есть: {target}")
    _copy_with_backup_api(str(src), target)
    if not _integrity_ok(target):
        target.unlink()
        raise BackupError("копия не прошла проверку целостности и удалена")
    if keep is not None:
        old = sorted(out_dir.glob(f"{src.stem}_*.db"))
        for path in old[:-keep] if keep > 0 else old:
            path.unlink()
    return target


def list_backups(dest_dir: str, stem: str | None = None) -> list[Path]:
    return sorted(Path(dest_dir).glob(f"{stem or '*'}_*.db")) if Path(dest_dir).is_dir() else []


def restore_backup(backup: str, db: str, force: bool = False, now: datetime | None = None) -> Path | None:
    """Put a backup in place of the database. With --force an existing database is first saved next to it
    as '<name>.before-restore-<time>'. Returns that safety copy (or None)."""
    src, target = Path(backup), Path(db)
    if not src.is_file() or not _integrity_ok(src):
        raise BackupError(f"резервная копия не найдена или повреждена: {backup}")
    safety = None
    if target.exists():
        if not force:
            raise BackupError(f"{db} уже существует; добавьте --force (старая версия будет сохранена рядом)")
        safety = target.with_name(f"{target.name}.before-restore-{(now or datetime.now()):%Y%m%d_%H%M%S}")
        _copy_with_backup_api(str(target), safety)
    target.parent.mkdir(parents=True, exist_ok=True)
    for extra in (target.with_name(target.name + "-wal"), target.with_name(target.name + "-shm")):
        extra.unlink(missing_ok=True)   # stale journal files of the replaced database
    shutil.copyfile(src, target)
    return safety


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Резервные копии базы кампании")
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="сделать резервную копию")
    b.add_argument("--db", required=True)
    b.add_argument("--to", required=True, help="папка для копий")
    b.add_argument("--keep", type=int, help="сколько последних копий хранить")
    l = sub.add_parser("list", help="показать копии")
    l.add_argument("--to", required=True)
    r = sub.add_parser("restore", help="восстановить базу из копии")
    r.add_argument("file")
    r.add_argument("--db", required=True)
    r.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.command == "backup":
            path = make_backup(args.db, args.to, args.keep)
            print(f"Готово: {path} ({path.stat().st_size // 1024} КБ)")
        elif args.command == "list":
            for p in list_backups(args.to):
                print(f"{p.name}  {p.stat().st_size // 1024} КБ")
        else:
            safety = restore_backup(args.file, args.db, args.force)
            print(f"Восстановлено в {args.db}." + (f" Прежняя версия сохранена как {safety}." if safety else ""))
    except BackupError as e:
        print(f"Ошибка: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
