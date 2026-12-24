"""Clocks, facts, mandatory changes, win/lose feedback, stats."""
import json

import pytest

from roleplay.agents import GameMaster, parse_gm_full
from roleplay.ai import FakeProvider, ModelRef, ModelRouter
from roleplay.db import repo
from roleplay.engine import DecisionRequest, ModelDecider, RoundEngine
from roleplay.stats import compute_stats, format_report
from tests.conftest import ScriptedDice, act, make_campaign, scripted


def reply(scene="Глава.", **extra):
    base = {"scene": scene, "changes": ["мир изменился"]}
    return json.dumps({**base, **extra}, ensure_ascii=False)


def gm_game(conn, gm_script, deciders, **kw):
    prov = FakeProvider(gm_script, name="gm")
    router = ModelRouter(conn, {"gm": prov}, ModelRef("gm", "m"), sleep=lambda s: None)
    return prov, RoundEngine(conn, deciders, narrator=GameMaster(router), **kw)


# ---- clocks ------------------------------------------------------------------------------
def test_clock_counts_down_and_fires_once(conn):
    cid, _ = make_campaign(conn)
    repo.add_clock(conn, cid, "Приказ", 2, consequence="свёрток увезли", created_round=1)
    assert repo.tick_clocks(conn, cid, 1) == []                      # not in the chapter it was created
    assert repo.tick_clocks(conn, cid, 2) == [] and repo.list_clocks(conn, cid)[0]["rounds_left"] == 1
    assert repo.tick_clocks(conn, cid, 2) == []                       # the same chapter again: no second tick
    fired = repo.tick_clocks(conn, cid, 3)
    assert [c["name"] for c in fired] == ["Приказ"] and repo.list_clocks(conn, cid)[0]["status"] == "fired"
    assert [c["name"] for c in repo.tick_clocks(conn, cid, 3)] == ["Приказ"]     # still reported for chapter 3
    assert repo.tick_clocks(conn, cid, 4) == []


def test_clock_actions_and_validation(conn):
    cid, _ = make_campaign(conn)
    k = repo.add_clock(conn, cid, "Шторм", 3)
    repo.update_clock(conn, k, "delay")
    assert repo.list_clocks(conn, cid)[0]["rounds_left"] == 4
    repo.update_clock(conn, k, "advance")
    repo.update_clock(conn, k, "advance")
    assert repo.list_clocks(conn, cid)[0]["rounds_left"] == 2
    repo.update_clock(conn, k, "stop")
    assert repo.list_clocks(conn, cid)[0]["status"] == "stopped"
    with pytest.raises(ValueError):
        repo.update_clock(conn, k, "взорвать")
    with pytest.raises(ValueError):
        repo.add_clock(conn, cid, "", 2)
    assert repo.find_clock(conn, cid, "шторм")["id"] == k


def test_master_sees_clocks_and_must_fire_expired_ones(conn):
    cid, (a, b) = make_campaign(conn)
    repo.add_clock(conn, cid, "Приказ сверху", 1, consequence="Свёрток увозят в ратушу.",
                   description="Десятник торопится.", created_round=0)
    repo.add_clock(conn, cid, "Шторм", 5, consequence="Порт закрыт.", created_round=0)
    prov, eng = gm_game(conn, [reply()], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    user = prov.calls[0]["messages"][0].content
    assert "СРОК ИСТЁК: «Приказ сверху». В этой главе ДОЛЖНО произойти: Свёрток увозят в ратушу." in user
    assert "«Шторм»: осталось раундов 4" in user
    system = prov.calls[0]["system"]
    assert "минимум одни активные часы угрозы" in system and "Если срок часов истёк" in system


def test_master_creates_and_updates_clocks_and_facts(conn):
    cid, (a, b) = make_campaign(conn)
    repo.add_clock(conn, cid, "Шторм", 4, created_round=0)
    chapter = reply("Глава.",
                    changes=["стража усилила оцепление", "хозяин таверны сбежал"],
                    facts=["Посыльного убили ножом", "Свёрток был в таверне"],
                    new_clocks=[{"name": "Облава", "rounds": 3, "consequence": "Стража прочёсывает переулки.",
                                 "description": "Десятник собирает людей"}, {"name": "Плохие", "rounds": "много"}],
                    clock_updates=[{"name": "шторм", "action": "stop"}, {"name": "Нет таких", "action": "stop"}])
    prov, eng = gm_game(conn, [chapter, reply("Вторая глава.")], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    clocks = {c["name"]: c for c in repo.list_clocks(conn, cid)}
    assert clocks["Облава"]["rounds_left"] == 3 and clocks["Облава"]["created_round"] == 1
    assert clocks["Шторм"]["status"] == "stopped" and "Плохие" not in clocks
    assert [f["text"] for f in repo.list_facts(conn, cid, "change")] == ["стража усилила оцепление", "хозяин таверны сбежал"]
    assert [f["text"] for f in repo.list_facts(conn, cid, "established")] == ["Посыльного убили ножом", "Свёрток был в таверне"]
    eng.play_round(cid)
    second = prov.calls[1]["messages"][0].content
    assert "- Посыльного убили ножом" in second and "«Облава»: осталось раундов 2" in second   # facts and ticks go on


def test_chapter_without_changes_is_asked_again_once(conn):
    cid, (a, b) = make_campaign(conn)
    empty = json.dumps({"scene": "Пустая глава.", "changes": []}, ensure_ascii=False)
    prov, eng = gm_game(conn, [empty, reply("Глава с изменениями.", changes=["появился патруль"])],
                        {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    assert len(prov.calls) == 2 and "changes пустое" in prov.calls[1]["messages"][0].content
    assert repo.chapters(conn, cid)[0]["body"] == "Глава с изменениями."


def test_chapter_still_accepted_if_the_master_keeps_omitting_changes(conn):
    cid, (a, b) = make_campaign(conn)
    empty = json.dumps({"scene": "Глава без списка.", "changes": []}, ensure_ascii=False)
    prov, eng = gm_game(conn, [empty, empty], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    assert repo.chapters(conn, cid)[0]["body"] == "Глава без списка." and len(prov.calls) == 2
    assert repo.list_facts(conn, cid, "change") == []


def test_parse_gm_full_new_fields_are_tolerant():
    r = parse_gm_full(json.dumps({"scene": "С.", "changes": ["а", "", 5, {"x": 1}, "б", "в", "г", "д"], "facts": "не список",
                                  "new_clocks": [{"name": "К", "rounds": 99}, {"name": "Н", "rounds": 0}, "мусор"],
                                  "clock_updates": [{"name": "К", "action": "stop"}, {"name": "К", "action": "взорвать"}]}))
    assert r.changes == ["а", "5", "б", "в"] and r.facts == [] and [c["rounds"] for c in r.new_clocks] == [20]
    assert r.clock_updates == [{"name": "К", "action": "stop"}]


# ---- master rules about wins, losses and guesses ---------------------------------------------------
def test_master_rules_cover_wins_losses_and_guesses(conn):
    cid, (a, b) = make_campaign(conn)
    prov, eng = gm_game(conn, [reply()], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    system = prov.calls[0]["system"]
    assert "обязывает NPC дать содержательный ответ" in system
    assert "Провал всегда создаёт осложнение" in system
    assert "Догадки и предположения персонажей" in system and "не становятся фактами" in system


def test_protocol_tells_the_master_that_a_won_attention_duel_needs_an_answer(conn):
    cid, (a, b) = make_campaign(conn)
    repo.add_npc(conn, cid, "Орн Калдер", aliases="десятник")
    prov, eng = gm_game(conn, [reply(), reply()],
                        {a: scripted([act("talk", "десятник", "Господин десятник!")]),
                         b: scripted([act("talk", "десятник", "Командир!")])},
                        dice=ScriptedDice({a: 17, b: 3}))
    eng.play_round(cid)
    eng.play_round(cid)
    protocol = prov.calls[1]["messages"][0].content
    assert "Ана: talk «десятник»; сказано или сделано: «Господин десятник!»; итог: успех: победил в споре за внимание, NPC обязан дать ему содержательный ответ" in protocol
    assert "Борис: talk «десятник»; сказано или сделано: «Командир!»; итог: ПРОВАЛ: собеседник не обратил на него внимания" in protocol


# ---- characters learn from failure ----------------------------------------------------------------------
def test_character_sees_how_its_actions_ended_and_is_told_to_change_tactics(conn):
    cid, (a, b) = make_campaign(conn)
    prov, eng = gm_game(conn, [reply(), reply()],
                        {a: scripted([act("use", "ключ", "Беру ключ.")]), b: scripted([act("use", "ключ", "Нет, мой!")])},
                        dice=ScriptedDice({a: 18, b: 2}))
    eng.play_round(cid)
    eng.start_round(cid)
    char = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char}, ModelRef("c", "m"), sleep=lambda s: None)
    rid = eng.current_round(cid)["id"]
    ModelDecider(router)(DecisionRequest(cid, rid, 2, 40, b, 3))      # the loser
    ModelDecider(router)(DecisionRequest(cid, rid, 2, 41, a, 3))      # the winner
    loser, winner = (c["messages"][0].content for c in char.calls)
    assert "Итоги твоих действий в прошлом раунде:\n- use «ключ»: ПРОВАЛ: проиграл спор" in loser
    assert "смени подход, цель или собеседника" in loser
    assert "use «ключ»: успех" in winner and "смени подход" not in winner


def test_repeated_failures_get_a_stronger_warning(conn):
    cid, (a, b) = make_campaign(conn)
    rounds = [conn.execute("INSERT INTO rounds(campaign_id, number, status) VALUES (?, ?, 'done')", (cid, n)).lastrowid
              for n in (1, 2, 3)]
    with conn:
        for i, rid in enumerate(rounds[:2]):
            conn.execute("INSERT INTO actions(round_id, character_id, operation_id, action_type, target, status, note)"
                         " VALUES (?, ?, ?, 'talk', 'человек в плаще', 'rejected', 'lost_conflict')", (rid, a, f"f{i}"))
    char = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char}, ModelRef("c", "m"), sleep=lambda s: None)
    ModelDecider(router)(DecisionRequest(cid, rounds[2], 3, 9, a, 3))
    assert "безуспешно добиваешься одного и того же: «человек в плаще»" in char.calls[0]["messages"][0].content


def test_first_round_has_no_feedback_block(conn):
    cid, (a, b) = make_campaign(conn)
    rid = conn.execute("INSERT INTO rounds(campaign_id, number) VALUES (?, 1)", (cid,)).lastrowid
    char = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char}, ModelRef("c", "m"), sleep=lambda s: None)
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 1, a, 3))
    assert "Итоги твоих действий" not in char.calls[0]["messages"][0].content


# ---- stats ------------------------------------------------------------------------------------------------
def test_stats_report_counts_calls_changes_and_repeats(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=3)
    prov, eng = gm_game(conn, [reply(changes=["а"]), reply(changes=["б", "в"]), reply(changes=[])],
                        {a: scripted([act("examine", "окно", "Смотрю в окно.")]), b: scripted([])})
    eng.play_round(cid)
    eng.deciders = {a: scripted([act("examine", "окно", "Опять изучаю окно, но внимательнее.")]), b: scripted([])}
    eng.play_round(cid)
    eng.deciders = {a: scripted([]), b: scripted([])}
    eng.play_round(cid)
    stats = compute_stats(conn, cid)
    r1, r2, r3 = stats["rounds"]
    assert (r1["changes"], r2["changes"], r3["changes"]) == (1, 2, 0)
    assert r1["actions"] == 1 and r2["actions"] == 1 and r1["repeat_share"] is None and r2["repeat_share"] == 1.0
    assert stats["totals"]["changes"] == 3 and stats["per_round"]["changes"] == 1.0
    text = format_report(stats)
    assert "Раунд" in text and "топтание на месте" in text and "раундов 3" in text.splitlines()[0]
    assert "не назвал ни одного изменения" in text and "Стоимость неизвестна" in text   # the fake provider has no prices


def test_stats_counts_model_calls_tokens_failures_and_cost(conn):
    cid, (a, b) = make_campaign(conn)
    rid = conn.execute("INSERT INTO rounds(campaign_id, number, status) VALUES (?, 1, 'done')", (cid,)).lastrowid
    with conn:
        for i, (role, status, tin, tout, known) in enumerate([("gm", "ok", 1000, 200, 0), ("character", "ok", 500, 50, 0),
                                                              ("character", "error", 0, 0, 1)]):
            conn.execute("INSERT INTO llm_requests(campaign_id, round_id, operation_id, role, provider, model, status,"
                         " input_tokens, output_tokens, cost, cost_known) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (cid, rid, f"o{i}", role, "p", "m", status, tin, tout, 0.01, known))
    stats = compute_stats(conn, cid)
    r = stats["rounds"][0]
    assert (r["calls"], r["calls_gm"], r["calls_char"], r["failed"], r["tokens_in"], r["tokens_out"]) == (3, 1, 2, 1, 1500, 250)
    assert stats["calls_without_price"] == 2
    assert "Стоимость неизвестна: для 2 вызовов" in format_report(stats)
