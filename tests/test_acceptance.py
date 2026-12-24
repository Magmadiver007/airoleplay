"""Acceptance: a mini campaign of 10 rounds with the game master, three AI characters on
different models and Пингвинни as the 'human', with a restart in the middle of a round."""
import json
import re

from roleplay.agents import GameMaster
from roleplay.ai import FakeProvider, ModelRef, ModelRouter
from roleplay.cast import CAST, PENGUINNI
from roleplay.db import connect, repo
from roleplay.engine import HumanDriver, ModelDecider, RoundEngine

VERBS = ["Осматриваю", "Обхожу", "Ощупываю", "Изучаю", "Проверяю", "Разглядываю", "Обследую", "Прикидываю",
         "Прислушиваюсь к", "Принюхиваюсь к"]
THINGS = ["старый сундук", "дверь погреба", "мокрый плащ", "ржавый якорь", "пустую бочку", "дымоход",
          "лодочный борт", "канатную бухту", "оконную раму", "каменную арку", "фонарный столб", "мешок с солью"]
TAILS = ["пока никто не смотрит", "стараясь не шуметь", "с нарастающим подозрением", "краем глаза следя за стражей",
         "ради собственного любопытства", "не доверяя первому впечатлению", "задержав дыхание",
         "вспоминая вчерашний день", "прикрываясь от дождя", "в тусклом свете фонаря", "как будто между делом"]


def distinct_line(n):
    return f"{VERBS[n % len(VERBS)]} {THINGS[(n * 7) % len(THINGS)]}, {TAILS[(n * 5) % len(TAILS)]}"


class Game:
    """Builds the whole setup from a database path; counters survive 'restarts' like a real world would."""

    def __init__(self, path, counters):
        self.counters = counters
        self.conn = connect(path)
        self.providers = {name: FakeProvider(self._character_reply, name=name) for name in ("p1", "p2", "p3")}
        self.providers["gm"] = FakeProvider(self._gm_reply, name="gm")

    # -- scripted "models" --------------------------------------------------------
    def _character_reply(self, *, model, system, messages):
        name = re.search(r"Ты персонаж ролевой игры: ([^.\n]+)", system).group(1)
        rnd = int(re.search(r"Раунд (\d+)", messages[0].content).group(1))
        i = self.counters.get((name, rnd), 0)
        self.counters[(name, rnd)] = i + 1
        n = self.counters.setdefault("serial", 0)
        self.counters["serial"] = n + 1
        if i == 0:
            return json.dumps({"action_type": "examine", "target": f"предмет {n}", "post": distinct_line(n),
                               "intent": f"думаю об этом {n} раз"}, ensure_ascii=False)
        if i == 1 and rnd % 3 == 0 and name in ("Элиан", "Рэн"):
            return json.dumps({"action_type": "use", "target": "ключ", "post": f"Тянусь за ключом, раунд {rnd}.",
                               "intent": "нужен ключ"}, ensure_ascii=False)
        if i == 1:
            return json.dumps({"action_type": "talk", "target": "стражник",
                               "post": f"Эй, служивый, {distinct_line(n + 3).lower()}?"}, ensure_ascii=False)
        return json.dumps({"action_type": "end_turn"})

    def _gm_reply(self, *, model, system, messages):
        n = int(re.search(r"Раунд (\d+)", messages[0].content).group(1))
        return json.dumps({"scene": f"Глава {n}. {distinct_line(n * 11)}, и над портом сгущается вечер.",
                           "notes": f"заметки после раунда {n}", "changes": [f"изменение {n}"]}, ensure_ascii=False)

    # -- wiring ---------------------------------------------------------------------
    def setup(self, cid=None):
        conn = self.conn
        if cid is None:
            cid = repo.create_campaign(conn, "Приёмка", {"ap_per_round": 4, "seed": 3, "premise": "Вельмор.",
                                                         "style": "Без грубости."})
            ids = [repo.add_character(conn, cid, **c) for c in CAST]
            ids.append(repo.add_character(conn, cid, **PENGUINNI))
            repo.add_clock(conn, cid, "Срок", 3, consequence="Свёрток увозят.")
        else:
            ids = [c["id"] for c in repo.list_characters(conn, cid)]
        eli, ren, mira, pen = ids
        router = ModelRouter(
            conn, self.providers, ModelRef("p1", "m1"), roles={"gm": ModelRef("gm", "m-gm")},
            personal={ren: ModelRef("p2", "m2"), pen: ModelRef("p3", "m3")}, sleep=lambda s: None)
        dec = ModelDecider(router)
        self.engine = RoundEngine(conn, {eli: dec, ren: dec, mira: dec}, narrator=GameMaster(router))
        self.driver = HumanDriver(self.engine, {pen: dec})      # Пингвинни: the human path, played by "AI"
        self.cid, self.ids = cid, ids
        return self


def test_ten_round_campaign_with_restart_in_the_middle(tmp_path):
    path, counters = str(tmp_path / "campaign.db"), {}
    game = Game(path, counters).setup()
    cid = game.cid
    for _ in range(5):
        assert game.driver.play_round(cid)[1] == "done"

    # round 6: stop after three actions, then "kill the application"
    round_id = game.engine.start_round(cid)
    for _ in range(3):
        game.engine.step(round_id)
    assert game.conn.execute("SELECT COUNT(*) FROM actions WHERE round_id = ?", (round_id,)).fetchone()[0] >= 1  # really mid-round
    spent_before = sum(r[0] for r in game.conn.execute("SELECT ap_cost FROM actions WHERE round_id = ?", (round_id,)))
    game.conn.close()

    game = Game(path, counters).setup(cid)                  # new process, same database
    resumed_id, status = game.driver.play_round(cid)
    assert resumed_id == round_id and status == "done"      # continued in place, no new round
    for _ in range(4):
        assert game.driver.play_round(cid)[1] == "done"

    conn = game.conn
    # --- ten finished rounds, one chapter each, in order
    assert [r["number"] for r in conn.execute("SELECT number FROM rounds WHERE status = 'done' ORDER BY number")] == list(range(1, 11))
    chapters = repo.chapters(conn, cid, limit=100)
    assert [c["round_number"] for c in chapters] == list(range(1, 11))
    assert len({c["body"] for c in chapters}) == 10                         # the story does not repeat itself

    # --- AP are never overspent and never spent twice by the restart
    for rnd, char, spent in conn.execute(
            "SELECT round_id, character_id, SUM(ap_cost) FROM actions GROUP BY round_id, character_id"):
        assert spent <= 4
    assert spent_before <= 4 * 4

    # --- no duplicated posts per character in a round, operations are unique
    dup = conn.execute("SELECT round_id, author_id, body, COUNT(*) c FROM posts WHERE author_id IS NOT NULL"
                       " GROUP BY round_id, author_id, body HAVING c > 1").fetchall()
    assert dup == []
    assert conn.execute("SELECT COUNT(*) - COUNT(DISTINCT operation_id) FROM llm_requests WHERE status = 'ok'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) - COUNT(DISTINCT operation_id) FROM actions").fetchone()[0] == 0

    # --- the master wrote exactly one chapter call per round; three character models and the master were used
    assert conn.execute("SELECT COUNT(*) FROM llm_requests WHERE role = 'gm' AND status = 'ok'").fetchone()[0] == 10
    assert {r[0] for r in conn.execute("SELECT DISTINCT provider FROM llm_requests")} == {"p1", "p2", "p3", "gm"}

    # --- dice: conflicts over the NPC and the key every round, each decided exactly once
    kinds = conn.execute("SELECT round_id, kind, target, COUNT(*) c FROM conflicts GROUP BY round_id, kind, target").fetchall()
    assert all(r["c"] == 1 for r in kinds) and {r["kind"] for r in kinds} == {"talk", "use"}
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'conflict_resolved'").fetchone()[0] == len(kinds)

    # --- the human stand-in really went through the human path and acted in every round
    pen = game.ids[3]
    assert pen not in game.engine.deciders
    assert conn.execute("SELECT COUNT(DISTINCT round_id) FROM actions WHERE character_id = ? AND action_type != 'end_turn'", (pen,)).fetchone()[0] == 10

    # --- the world moves by itself: every chapter reports a change, the clock fired exactly once, in chapter 3
    assert len(repo.list_facts(conn, cid, "change")) == 10
    clock = repo.list_clocks(conn, cid)[0]
    assert clock["status"] == "fired" and clock["fired_round"] == 3           # created before chapter 1, 3 rounds
    assert conn.execute("SELECT COUNT(*) FROM llm_requests WHERE role = 'gm' AND status = 'ok'").fetchone()[0] == 10

    # --- secrets: nobody's private intent or notes ever reached a character prompt
    for prov in game.providers.values():
        if prov.name != "gm":
            for call in prov.calls:
                assert "заметки после раунда" not in call["system"] + call["messages"][0].content
                assert "думаю об этом" not in call["messages"][0].content
