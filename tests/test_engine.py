import pytest

from roleplay.ai import FakeProvider, ModelRef, ModelRouter, ProviderError
from roleplay.db import connect, repo
from roleplay.engine import ActionParseError, ModelDecider, RoundEngine, parse_action
from tests.conftest import act, make_campaign, scripted


def ap(conn, char_id):
    return repo.get_state(conn, char_id)["ap"]


def actions(conn, char_id=None):
    sql = "SELECT * FROM actions" + (" WHERE character_id = ?" if char_id else "") + " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, (char_id,) if char_id else ())]


# ---- parsing --------------------------------------------------------------
def test_parse_handles_fences_and_noise():
    a = parse_action('Вот ответ:\n```json\n{"action_type": "explore", "post": "иду"}\n```')
    assert a.action_type.value == "explore"


@pytest.mark.parametrize("raw", ["", "не json", "[1]", '{"action_type": "fly"}', '{"action_type": "talk"}'])
def test_parse_rejects_bad_input(raw):
    with pytest.raises(ActionParseError):
        parse_action(raw)


# ---- round lifecycle -------------------------------------------------------
def test_round_grants_ap_and_ends_when_all_spent(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=2)
    eng = RoundEngine(conn, {
        a: scripted([act("examine", "дверь"), act("examine", "окно")]),
        b: scripted([act("examine", "стол"), act("examine", "пол")]),
    })
    round_id, status = eng.play_round(cid)
    assert status == "done"
    assert ap(conn, a) == ap(conn, b) == 0
    assert len([x for x in actions(conn) if x["status"] == "accepted"]) == 4
    assert conn.execute("SELECT status FROM rounds WHERE id = ?", (round_id,)).fetchone()[0] == "done"


def test_end_turn_burns_remaining_ap(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("end_turn")]), b: scripted([act("end_turn")])})
    _, status = eng.play_round(cid)
    assert status == "done" and ap(conn, a) == 0 and ap(conn, b) == 0


def test_next_round_regrants_ap(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])})
    r1, _ = eng.play_round(cid)
    r2, _ = eng.play_round(cid)
    assert r2 != r1
    assert [r["number"] for r in conn.execute("SELECT number FROM rounds ORDER BY id")] == [1, 2]


def test_narrator_text_becomes_gm_post(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])},
                      narrator=lambda ctx: f"Над городом ночь {ctx['round_number']}.")
    eng.play_round(cid)
    first = repo.feed(conn, cid)[0]
    assert first["kind"] == "gm" and first["body"] == "Над городом ночь 1."


# ---- AP rules --------------------------------------------------------------
def test_engine_ignores_model_declared_cost(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    eng = RoundEngine(conn, {a: scripted([act("explore", "подвал", ap_cost=0)]), b: scripted([])})
    eng.play_round(cid)
    explore = [x for x in actions(conn, a) if x["action_type"] == "explore"][0]
    assert explore["ap_cost"] == 2


def test_action_without_enough_ap_is_rejected(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1)
    eng = RoundEngine(conn, {a: scripted([act("explore", "подвал")]), b: scripted([])})
    eng.play_round(cid)
    first = actions(conn, a)[0]
    assert first["status"] == "rejected" and first["note"] == "not_enough_ap" and first["ap_cost"] == 0


def test_talk_start_costs_ap_then_free_lines_then_costs_again(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4, free_talk_limit=3)
    eng = RoundEngine(conn, {a: scripted([act("talk", "Борис", f"реплика {i}") for i in range(5)]),
                             b: scripted([])})
    eng.play_round(cid)
    talks = [x["ap_cost"] for x in actions(conn, a) if x["action_type"] == "talk"]
    assert talks == [1, 0, 0, 0, 1]


def test_talk_to_unknown_npc_works(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("talk", "стражник"), act("talk", "Стражник")]), b: scripted([])})
    eng.play_round(cid)
    assert [x["ap_cost"] for x in actions(conn, a) if x["action_type"] == "talk"] == [1, 0]


def test_same_target_use_goes_to_game_master(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "беру")]),
                             b: scripted([act("use", "Ключ", "хватаю")])})
    round_id, _ = eng.play_round(cid)
    statuses = sorted(x["status"] for x in actions(conn) if x["action_type"] == "use")
    assert statuses == ["accepted", "pending_gm"]
    pending = eng.pending_conflicts(round_id)
    assert len(pending) == 1
    eng.resolve_conflict(pending[0]["id"], "Ключ достаётся тому, кто быстрее.")
    assert eng.pending_conflicts(round_id) == []
    assert any(r["body"].startswith("Ключ достаётся") for r in repo.feed(conn, cid))


def test_examining_same_target_is_not_a_conflict(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("examine", "тело")]), b: scripted([act("examine", "тело")])})
    eng.play_round(cid)
    assert all(x["status"] != "pending_gm" for x in actions(conn))


# ---- robustness ------------------------------------------------------------
def test_bad_reply_gets_one_retry_with_error_text(conn):
    cid, (a, b) = make_campaign(conn)
    seen = []

    def flaky(req):
        seen.append((req.attempt, req.last_error))
        return "это не json" if req.attempt == 0 else act("end_turn")

    eng = RoundEngine(conn, {a: flaky, b: scripted([])})
    eng.play_round(cid)
    assert seen[0] == (0, None) and seen[1][0] == 1 and seen[1][1]
    assert any(x["action_type"] == "end_turn" for x in actions(conn, a))


def test_two_bad_replies_become_a_wait(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: lambda req: "мусор", b: scripted([])})
    eng.play_round(cid)
    first = actions(conn, a)[0]
    assert first["action_type"] == "wait" and first["note"].startswith("invalid_response")


def test_provider_failure_does_not_stop_other_characters(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1)

    def broken(req):
        raise ProviderError("provider down")

    eng = RoundEngine(conn, {a: broken, b: scripted([act("examine", "дверь")])})
    _, status = eng.play_round(cid)
    assert status == "done"
    assert any(x["status"] == "accepted" and x["action_type"] == "examine" for x in actions(conn, b))
    assert actions(conn, a)[0]["note"].startswith("provider_error")


def test_everyone_waiting_ends_the_round(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: lambda r: act("wait"), b: lambda r: act("wait")})
    round_id, status = eng.play_round(cid)
    assert status == "done"
    assert len(actions(conn)) == 2
    assert conn.execute("SELECT payload FROM events WHERE type = 'round_finished'").fetchone()[0] == '{"reason": "stalled"}'


def test_slot_limit_prevents_endless_round(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1000, max_slots_per_round=5)
    eng = RoundEngine(conn, {a: lambda r: act("talk", "стражник"), b: lambda r: act("talk", "стражник")})
    _, status = eng.play_round(cid)
    assert status == "done" and len(actions(conn)) == 5


def test_duplicate_operation_does_not_spend_ap_twice(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])})
    round_id = eng.start_round(cid)
    rnd = eng._round(round_id)
    from roleplay.engine import AgentAction
    action = AgentAction(action_type="explore", target="x")
    assert eng._apply(rnd, a, action, slot=0) == "accepted"
    assert eng._apply(rnd, a, action, slot=0) == "duplicate"
    assert ap(conn, a) == 2 and len(actions(conn, a)) == 1


# ---- persistence and humans ---------------------------------------------------
def test_game_resumes_in_the_middle_of_a_round_after_restart(tmp_path):
    path = str(tmp_path / "game.db")
    c1 = connect(path)
    cid, (a, b) = make_campaign(c1, ap_per_round=3)
    eng1 = RoundEngine(c1, {a: scripted([act("examine", "x1"), act("examine", "x2"), act("examine", "x3")]),
                            b: scripted([act("examine", "y1"), act("examine", "y2"), act("examine", "y3")])})
    round_id = eng1.start_round(cid)
    eng1.step(round_id)
    eng1.step(round_id)
    spent = sum(3 - ap(c1, c) for c in (a, b))
    assert spent == 2
    c1.close()  # "application closed"

    c2 = connect(path)
    eng2 = RoundEngine(c2, {a: scripted([act("examine", "x4"), act("examine", "x5")]),
                            b: scripted([act("examine", "y4"), act("examine", "y5")])})
    resumed_id, status = eng2.play_round(cid)
    assert resumed_id == round_id and status == "done"
    assert c2.execute("SELECT COUNT(*) FROM rounds").fetchone()[0] == 1
    assert ap(c2, a) == ap(c2, b) == 0
    assert c2.execute("SELECT COUNT(*) FROM actions WHERE status = 'accepted'").fetchone()[0] == 6


def test_round_waits_for_human_player(conn):
    cid = repo.create_campaign(conn, "H", {"ap_per_round": 2})
    ai = repo.add_character(conn, cid, "Бот")
    human = repo.add_character(conn, cid, "Жена", is_human=True)
    eng = RoundEngine(conn, {ai: scripted([])})  # no decider for the human
    round_id, status = eng.play_round(cid)
    assert status == "waiting_human"
    assert eng.submit_action(round_id, human, act("examine", "сундук", "Открываю сундук.")) == "accepted"
    assert eng.submit_action(round_id, human, act("end_turn")) == "accepted"
    assert eng.run_action_phase(round_id) == "done"
    assert any(p["author"] == "Жена" for p in repo.feed(conn, cid))


def test_submit_action_validates_input(conn):
    cid = repo.create_campaign(conn, "H")
    human = repo.add_character(conn, cid, "Жена", is_human=True)
    eng = RoundEngine(conn, {})
    round_id = eng.start_round(cid)
    with pytest.raises(ActionParseError):
        eng.submit_action(round_id, human, "привет")


# ---- model layer inside the engine ----------------------------------------------
def make_router(conn, providers, **kw):
    return ModelRouter(conn, providers, ModelRef("p1", "m"), sleep=lambda s: None, **kw)


def test_two_providers_play_in_one_campaign(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=2)
    p1 = FakeProvider.cycle([act("examine", "дверь", "Смотрю на дверь."), act("end_turn")], name="p1")
    p2 = FakeProvider.cycle([act("examine", "окно", "Смотрю в окно."), act("end_turn")], name="p2")
    router = make_router(conn, {"p1": p1, "p2": p2}, personal={b: ModelRef("p2", "m2")})
    dec = ModelDecider(router)
    eng = RoundEngine(conn, {a: dec, b: dec})
    _, status = eng.play_round(cid)
    assert status == "done"
    used = {r["provider"] for r in conn.execute("SELECT provider FROM llm_requests")}
    assert used == {"p1", "p2"}
    assert len(p1.calls) >= 1 and len(p2.calls) >= 1


def test_budget_pauses_game_and_it_can_continue(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4, max_calls_per_round=2)
    prov = FakeProvider.cycle([act("examine", "что-то"), act("end_turn")], name="p1")
    router = make_router(conn, {"p1": prov})
    dec = ModelDecider(router)
    eng = RoundEngine(conn, {a: dec, b: dec})
    round_id, status = eng.play_round(cid)
    assert status == "paused"
    assert conn.execute("SELECT status FROM rounds WHERE id = ?", (round_id,)).fetchone()[0] == "paused"
    repo.update_settings(conn, cid, max_calls_per_round=100)
    same_id, status = eng.play_round(cid)
    assert same_id == round_id and status == "done"


def test_model_decider_prompt_has_own_character_but_not_other_secrets(conn):
    cid = repo.create_campaign(conn, "S")
    a = repo.add_character(conn, cid, "Ана", secrets="знает имя торговца")
    b = repo.add_character(conn, cid, "Борис", secrets="СЕКРЕТ-БОРИСА")
    prov = FakeProvider.cycle([act("end_turn")], name="p1")
    dec = ModelDecider(make_router(conn, {"p1": prov}))
    eng = RoundEngine(conn, {a: dec})
    round_id = eng.start_round(cid)
    eng._decide(eng._round(round_id), a, 0, 4)
    system = prov.calls[0]["system"]
    assert "знает имя торговца" in system and "СЕКРЕТ-БОРИСА" not in system
