import json

import pytest

from roleplay.agents import GameMaster, parse_gm_reply
from roleplay.ai import FakeProvider, ModelRef, ModelRouter, ProviderError
from roleplay.db import repo
from roleplay.engine import ModelDecider, RoundEngine
from tests.conftest import ScriptedDice, act, make_campaign, scripted


def gm_reply(scene, notes="Тайна: торговец связан с гильдией"):
    return json.dumps({"scene": scene, "notes": notes, "changes": ["мир изменился"]}, ensure_ascii=False)


def new_round(conn, cid, number):
    with conn:
        return conn.execute("INSERT INTO rounds(campaign_id, number) VALUES (?, ?)", (cid, number)).lastrowid


def make_router(conn, script, **kw):
    prov = FakeProvider(script, name="p")
    return prov, ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=lambda s: None, **kw)


# ---- parsing --------------------------------------------------------------------
def test_parse_gm_reply_variants():
    assert parse_gm_reply('{"scene": "Ночь.", "notes": "план"}') == ("Ночь.", "план")
    assert parse_gm_reply('Вот:\n```json\n{"scene": "Утро."}\n```') == ("Утро.", None)


@pytest.mark.parametrize("raw", ["", "просто текст", '{"notes": "x"}', '{"scene": "  "}', "[1]"])
def test_parse_gm_reply_rejects_missing_scene(raw):
    with pytest.raises(ValueError):
        parse_gm_reply(raw)


# ---- narration --------------------------------------------------------------------
def test_master_narrates_and_stores_hidden_notes(conn):
    cid, (a, b) = make_campaign(conn, premise="Город Вельмор.", style="Без грубой брани.")
    prov, router = make_router(conn, [gm_reply("Над городом сгущается ночь.")])
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])}, narrator=GameMaster(router))
    eng.play_round(cid)
    assert repo.feed(conn, cid)[0]["body"] == "Над городом сгущается ночь."
    assert repo.get_world(conn, cid, "gm_notes") == "Тайна: торговец связан с гильдией"
    prompt = prov.calls[0]["system"] + prov.calls[0]["messages"][0].content
    assert "Город Вельмор." in prompt and "Без грубой брани." in prompt and "первый раунд" in prompt


def test_master_notes_never_reach_characters(conn):
    cid, (a, b) = make_campaign(conn)
    _, gm_router = make_router(conn, [gm_reply("Ночь.")])
    char_prov = FakeProvider.cycle([act("end_turn")], name="c")
    char_router = ModelRouter(conn, {"c": char_prov}, ModelRef("c", "m"), sleep=lambda s: None)
    dec = ModelDecider(char_router)
    eng = RoundEngine(conn, {a: dec, b: dec}, narrator=GameMaster(gm_router))
    eng.play_round(cid)
    assert char_prov.calls
    for call in char_prov.calls:
        assert "торговец связан с гильдией" not in call["system"] + call["messages"][0].content


def test_master_gets_dice_results_of_previous_round(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, [gm_reply("Ночь."), gm_reply("Утро после спора.")])
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "Беру ключ.")]),
                             b: scripted([act("use", "ключ", "Нет, мой!")])},
                      narrator=GameMaster(router), dice=ScriptedDice({a: 14, b: 6}))
    eng.play_round(cid)
    eng.play_round(cid)
    second = prov.calls[1]["messages"][0].content
    assert "Спор за предмет «ключ»: Ана 14, Борис 6; победил Ана." in second
    assert "Беру ключ." in second and "Раунд 2" in second


def test_master_retries_bad_json_then_uses_text_as_scene(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, ["не json", gm_reply("Сцена после исправления.")])
    r1 = new_round(conn, cid, 1)
    scene = GameMaster(router).narrate_round({"campaign_id": cid, "round_id": r1, "round_number": 1,
                                              "previous_round_id": None})
    assert scene == "Сцена после исправления." and len(prov.calls) == 2
    assert "не подошёл" in prov.calls[1]["messages"][0].content

    prov2, router2 = make_router(conn, ["Просто описание без JSON.", "Опять без JSON."])
    r2 = new_round(conn, cid, 2)
    scene2 = GameMaster(router2).narrate_round({"campaign_id": cid, "round_id": r2, "round_number": 2,
                                                "previous_round_id": r1})
    assert scene2 == "Опять без JSON."          # the game goes on instead of stopping


def test_master_sees_whispers_but_prompt_has_no_secret_notes_leak_to_feed(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, [gm_reply("Ночь."), gm_reply("Утро.")])
    eng = RoundEngine(conn, {a: scripted([act("talk", "Борис", "Тайное слово.", private=True)]), b: scripted([])},
                      narrator=GameMaster(router))
    eng.play_round(cid)
    eng.play_round(cid)
    assert "Тайное слово." in prov.calls[1]["messages"][0].content   # the master sees everything


# ---- failures pause the game instead of crashing it -------------------------------------
def test_master_budget_pauses_before_narration_and_game_continues(conn):
    cid, (a, b) = make_campaign(conn, max_calls_per_round=0)
    prov, router = make_router(conn, [gm_reply("Ночь.")])
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])}, narrator=GameMaster(router))
    round_id, status = eng.play_round(cid)
    assert status == "paused" and "limit" in eng.last_error
    assert conn.execute("SELECT status FROM rounds WHERE id = ?", (round_id,)).fetchone()[0] == "narrative"
    repo.update_settings(conn, cid, max_calls_per_round=10)
    same_id, status = eng.play_round(cid)
    assert same_id == round_id and status == "done"


def test_master_provider_error_pauses_and_retry_succeeds(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, [ProviderError("мастер недоступен"), gm_reply("Ночь.")])
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])}, narrator=GameMaster(router))
    round_id, status = eng.play_round(cid)
    assert status == "paused" and "мастер недоступен" in eng.last_error
    assert eng.play_round(cid) == (round_id, "done")
    assert repo.feed(conn, cid)[0]["body"] == "Ночь."


def test_narration_is_not_requested_twice_for_the_same_round(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, [gm_reply("Ночь."), gm_reply("Лишний вызов.")])
    gm = GameMaster(router)
    ctx = {"campaign_id": cid, "round_id": new_round(conn, cid, 1), "round_number": 1, "previous_round_id": None}
    first, second = gm.narrate_round(ctx), gm.narrate_round(ctx)
    assert first == second == "Ночь." and len(prov.calls) == 1          # cached by operation_id


def test_master_sees_private_intents_but_they_stay_out_of_the_feed(conn):
    cid, (a, b) = make_campaign(conn)
    prov, router = make_router(conn, [gm_reply("Ночь."), gm_reply("Утро.")])
    eng = RoundEngine(conn, {a: scripted([act("examine", "знак", "Смотрю на знак.", intent="Это знак моей гильдии, меня ищут")]),
                             b: scripted([])}, narrator=GameMaster(router))
    eng.play_round(cid)
    eng.play_round(cid)
    assert "Это знак моей гильдии, меня ищут" in prov.calls[1]["messages"][0].content
    assert all("моей гильдии" not in p["body"] for p in repo.feed(conn, cid))
