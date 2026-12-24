"""Live progress for long runs: prints new posts as they appear in the database.

Runs in a background thread with its own connection, so the game loop is untouched.
Also prints a heartbeat when nothing new has happened for a while (model calls can be slow
and the rate limiter may be waiting), including the latest provider error.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Callable

from .db import repo


def format_post(p: dict) -> str:
    if p["is_chapter"]:
        return f"\n=== Глава {p['round_number']} ===\n{p['body']}\n"
    return f"[R{p['round_number']}] {p['author']}: {p['body']}\n"


class FeedWatcher:
    def __init__(self, db_path: str, campaign_id: int, emit: Callable[[str], None] | None = None,
                 interval: float = 1.0, heartbeat: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.db_path, self.campaign_id = db_path, campaign_id
        self.emit = emit or (lambda text: print(text, flush=True))
        self.interval, self.heartbeat, self._clock = interval, heartbeat, clock
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._last_id = 0
        self._started = clock()
        self._quiet_since = clock()

    def start(self) -> "FeedWatcher":
        with sqlite3.connect(self.db_path, timeout=5) as c:     # do not replay posts of earlier runs
            c.row_factory = sqlite3.Row
            posts = repo.feed(c, self.campaign_id)
            self._last_id = posts[-1]["id"] if posts else 0
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            while not self._stop.is_set():
                self._poll(conn)
                self._stop.wait(self.interval)
            self._poll(conn)   # whatever appeared at the very end
        finally:
            conn.close()

    def _poll(self, conn: sqlite3.Connection) -> None:
        try:
            fresh = [p for p in repo.feed(conn, self.campaign_id) if p["id"] > self._last_id]
            for p in fresh:
                self._last_id = p["id"]
                self.emit(format_post(p))
            now = self._clock()
            if fresh:
                self._quiet_since = now
            elif now - self._quiet_since >= self.heartbeat:
                self._quiet_since = now
                self.emit(self._heartbeat_text(conn, now))
        except sqlite3.Error:
            pass   # the database is busy for a moment; try again next time

    def _heartbeat_text(self, conn: sqlite3.Connection, now: float) -> str:
        total, failed = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(status = 'error'), 0) FROM llm_requests WHERE campaign_id = ?",
            (self.campaign_id,),
        ).fetchone()
        last = conn.execute(
            "SELECT error FROM llm_requests WHERE campaign_id = ? AND status = 'error' ORDER BY id DESC LIMIT 1",
            (self.campaign_id,),
        ).fetchone()
        tail = f"; последняя ошибка: {str(last['error'])[:120]}" if last else ""
        return f"… работаю уже {now - self._started:.0f} с: обращений к моделям {total}, неудачных {failed}{tail}"
