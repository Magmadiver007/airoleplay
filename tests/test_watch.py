import itertools
import time

from roleplay.db import connect, repo
from roleplay.watch import FeedWatcher, format_post
from tests.conftest import make_campaign


def wait_for(predicate, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_format_post_chapter_and_regular():
    chapter = {"is_chapter": 1, "round_number": 2, "body": "Текст главы.", "author": "Мастер"}
    regular = {"is_chapter": 0, "round_number": 2, "body": "Привет!", "author": "Ана"}
    assert "=== Глава 2 ===" in format_post(chapter) and "Текст главы." in format_post(chapter)
    assert format_post(regular) == "[R2] Ана: Привет!\n"


def test_watcher_prints_new_posts_while_the_game_is_running(tmp_path):
    path = str(tmp_path / "g.db")
    conn = connect(path)
    cid, (a, b) = make_campaign(conn)
    with conn:
        repo.add_post(conn, cid, None, "Старый пост из прошлого запуска", author_id=a)
    out = []
    watcher = FeedWatcher(path, cid, emit=out.append, interval=0.02).start()
    with conn:
        repo.add_post(conn, cid, None, "Новый пост", author_id=a)
    assert wait_for(lambda: any("Новый пост" in t for t in out))     # appears while the run is still going
    watcher.stop()
    assert not any("Старый пост" in t for t in out)                  # earlier posts are not replayed
    assert watcher._thread.is_alive() is False


def test_watcher_heartbeat_reports_progress_and_last_error(tmp_path):
    path = str(tmp_path / "g.db")
    conn = connect(path)
    cid, _ = make_campaign(conn)
    with conn:
        conn.execute("INSERT INTO llm_requests(campaign_id, operation_id, role, provider, model, status, error)"
                     " VALUES (?, 'a', 'r', 'p', 'm', 'ok', NULL)", (cid,))
        conn.execute("INSERT INTO llm_requests(campaign_id, operation_id, role, provider, model, status, error)"
                     " VALUES (?, 'b', 'r', 'p', 'm', 'error', 'HTTP 429: квота')", (cid,))
    ticks = itertools.count(0, 10)                       # a fake clock: every reading is 10 s later
    out = []
    watcher = FeedWatcher(path, cid, emit=out.append, interval=0.02, heartbeat=25, clock=lambda: float(next(ticks))).start()
    assert wait_for(lambda: any("работаю" in t for t in out))
    watcher.stop()
    beat = next(t for t in out if "работаю" in t)
    assert "обращений к моделям 2, неудачных 1" in beat and "HTTP 429: квота" in beat
