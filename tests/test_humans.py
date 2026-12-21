import json

from roleplay.ai import BudgetExceeded, FakeProvider, ModelRef, ModelRouter, ProviderError
from roleplay.db import repo
from roleplay.engine import HumanDriver, ModelDecider, RoundEngine
from tests.conftest import add_penguinni, act, make_campaign, scripted


def setup(conn, **settings):
    cid, (a,) = make_campaign(conn, names=("Ана",), **settings)
    pen = add_penguinni(conn, cid)
    return cid, a, pen


def test_penguinni_is_a_human_that_the_engine_waits_for(conn):
    cid, a, pen = setup(conn)
    assert repo.get_character(conn, pen)["name"] == "Пингвинни" and repo.get_character(conn, pen)["is_human"]
    eng = RoundEngine(conn, {a: scripted([])})
    round_id, status = eng.play_round(cid)
    # whoever is picked first: either Ана ends her turn and then the round waits for Пингвинни
    assert status == "waiting_human" and eng.waiting_for == pen


def test_driver_plays_penguinni_through_submit_action(conn):
    cid, a, pen = setup(conn, ap_per_round=2)
    eng = RoundEngine(conn, {a: scripted([act("examine", "дверь", "Ана смотрит на дверь.")])})
    submitted = []

    def penguinni(req):
        submitted.append(req.character_id)
        return act("examine", "сундук", "Пингвинни ковыряется в сундуке.") if len(submitted) == 1 else act("end_turn")

    driver = HumanDriver(eng, {pen: penguinni})
    round_id, status = driver.play_round(cid)
    assert status == "done" and set(submitted) == {pen}
    assert "Пингвинни ковыряется в сундуке." in [p["body"] for p in repo.feed(conn, cid)]
    assert pen not in eng.deciders                             # she never had a decider


def test_without_a_stand_in_the_round_keeps_waiting_for_a_real_person(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])})
    driver = HumanDriver(eng, {})
    assert driver.play_round(cid)[1] == "waiting_human"
    round_id = eng.current_round(cid)["id"]
    eng.submit_action(round_id, pen, act("end_turn"))           # the real player answers later
    assert eng.run_action_phase(round_id) == "done"


def test_invalid_replies_fall_back_to_ending_the_turn(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])})
    errors = []

    def garbage(req):
        errors.append(req.last_error)
        return "я не умею в JSON"

    _, status = HumanDriver(eng, {pen: garbage}).play_round(cid)
    assert status == "done" and errors[0] is None and errors[1]   # one retry with the error text
    assert conn.execute("SELECT COUNT(*) FROM actions WHERE character_id = ? AND action_type = 'end_turn'", (pen,)).fetchone()[0] == 1


def test_provider_failure_makes_the_stand_in_wait(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])})

    def down(req):
        raise ProviderError("модель недоступна")

    round_id, status = HumanDriver(eng, {pen: down}).play_round(cid)
    assert status == "done"                      # her wait counts as idle: the round ends by the stall guard
    assert conn.execute("SELECT action_type FROM actions WHERE character_id = ?", (pen,)).fetchone()[0] == "wait"


def test_budget_trouble_pauses_the_round_and_it_can_continue(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])})
    broke = [True]

    def penguinni(req):
        if broke[0]:
            raise BudgetExceeded("лимит")
        return act("end_turn")

    driver = HumanDriver(eng, {pen: penguinni})
    round_id, status = driver.play_round(cid)
    assert status == "paused" and "лимит" in eng.last_error
    assert conn.execute("SELECT status FROM rounds WHERE id = ?", (round_id,)).fetchone()[0] == "paused"
    broke[0] = False
    assert driver.play_round(cid) == (round_id, "done")
