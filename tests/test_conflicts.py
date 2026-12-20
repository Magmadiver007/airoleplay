import json

import pytest

from roleplay.db import repo
from roleplay.engine import EngineConfigError, ModelDecider, RoundEngine
from roleplay.ai import FakeProvider, ModelRef, ModelRouter
from tests.conftest import ScriptedDice, act, make_campaign, scripted


def actions(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM actions ORDER BY id")]


def bodies(conn, cid, viewer=None):
    return [p["body"] for p in repo.feed(conn, cid, viewer_id=viewer)]


# ---- dice: use ---------------------------------------------------------------
def test_use_conflict_is_resolved_by_d20(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "Беру ключ.")]),
                             b: scripted([act("use", "Ключ", "Хватаю ключ!")])},
                      dice=ScriptedDice({a: 15, b: 8}))
    round_id, status = eng.play_round(cid)
    assert status == "done"
    use = {x["character_id"]: x for x in actions(conn) if x["action_type"] == "use"}
    assert use[a]["status"] == "accepted"
    assert use[b]["status"] == "rejected" and use[b]["note"] == "lost_conflict"
    feed = bodies(conn, cid)
    assert "Беру ключ." in feed and "Хватаю ключ!" not in feed      # the loser's claim is never published
    dice_post = next(t for t in feed if t.startswith("🎲"))
    assert "Ана 15" in dice_post and "Борис 8" in dice_post and "Побеждает Ана" in dice_post
    conflict = eng.conflicts(round_id)[0]
    assert conflict["winner"] == "Ана" and conflict["kind"] == "use"
    assert {e["name"]: e["roll"] for e in conflict["entries"]} == {"Ана": 15, "Борис": 8}
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'conflict_resolved'").fetchone()[0] == 1


def test_tie_is_rerolled_between_tied_characters_only(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "Беру.")]), b: scripted([act("use", "ключ", "Нет, я.")])},
                      dice=ScriptedDice({a: [10, 5], b: [10, 12]}))
    round_id, _ = eng.play_round(cid)
    conflict = eng.conflicts(round_id)[0]
    assert conflict["winner"] == "Борис"
    rolls = {e["name"]: json.loads(e["rolls"]) for e in conflict["entries"]}
    assert rolls == {"Ана": [10, 5], "Борис": [10, 12]}


def test_three_way_conflict_has_one_winner(conn):
    cid, (a, b, c) = make_campaign(conn, names=("Ана", "Борис", "Вера"))
    eng = RoundEngine(conn, {a: scripted([act("use", "меч", "а")]), b: scripted([act("use", "меч", "б")]),
                             c: scripted([act("use", "меч", "в")])}, dice=ScriptedDice({a: 5, b: 18, c: 11}))
    eng.play_round(cid)
    use = [x for x in actions(conn) if x["action_type"] == "use"]
    assert sorted(x["status"] for x in use) == ["accepted", "rejected", "rejected"]
    assert [x["character_id"] for x in use if x["status"] == "accepted"] == [b]


def test_modifiers_hook_is_applied(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "а")]), b: scripted([act("use", "ключ", "б")])},
                      dice=ScriptedDice({a: 15, b: 12}),
                      modifier_for=lambda char, kind, key: 5 if char == b else 0)
    round_id, _ = eng.play_round(cid)
    conflict = eng.conflicts(round_id)[0]
    assert conflict["winner"] == "Борис"
    assert any("12+5=17" in t for t in bodies(conn, cid))


def test_default_dice_is_reproducible_and_in_range(conn):
    cid, (a, b) = make_campaign(conn, seed=7)
    results = []
    for _ in range(2):
        c = __import__("roleplay.db", fromlist=["connect"]).connect(":memory:")
        cid2, (a2, b2) = make_campaign(c, seed=7)
        eng = RoundEngine(c, {a2: scripted([act("use", "ключ", "а")]), b2: scripted([act("use", "ключ", "б")])})
        rid, _ = eng.play_round(cid2)
        results.append([(e["name"], e["roll"]) for e in eng.conflicts(rid)[0]["entries"]])
    assert results[0] == results[1] and all(1 <= r <= 20 for _, r in results[0])


def test_use_without_competition_is_held_until_round_end(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "факел", "Зажигаю факел.")]), b: scripted([])})
    round_id = eng.start_round(cid)
    while (res := eng.step(round_id)).status == "acted":
        assert "Зажигаю факел." not in bodies(conn, cid)         # not published while the round runs
    assert res.status == "done"
    assert "Зажигаю факел." in bodies(conn, cid)
    assert [x["status"] for x in actions(conn) if x["action_type"] == "use"] == ["accepted"]
    assert eng.conflicts(round_id) == []


# ---- dice: talk ----------------------------------------------------------------
def test_conversation_start_with_same_target_is_contested(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("talk", "стражник", "Эй, служивый!")]),
                             b: scripted([act("talk", "Стражник", "Командир, на два слова!")])},
                      dice=ScriptedDice({a: 3, b: 19}))
    round_id, _ = eng.play_round(cid)
    talk = {x["character_id"]: x for x in actions(conn) if x["action_type"] == "talk"}
    assert talk[b]["status"] == "accepted" and talk[a]["status"] == "rejected"
    assert talk[a]["note"] == "lost_conflict"
    assert {"Эй, служивый!", "Командир, на два слова!"} <= set(bodies(conn, cid))  # words were spoken anyway
    assert eng.conflicts(round_id)[0]["kind"] == "talk"


def test_free_follow_up_lines_do_not_start_a_contest(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("talk", "стражник", "Эй!"), act("talk", "стражник", "Слушай!")]),
                             b: scripted([])})
    round_id, _ = eng.play_round(cid)
    assert eng.conflicts(round_id) == []


def test_different_targets_do_not_conflict(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "а")]), b: scripted([act("use", "свиток", "б")])})
    round_id, _ = eng.play_round(cid)
    assert eng.conflicts(round_id) == []
    assert [x["status"] for x in actions(conn) if x["action_type"] == "use"] == ["accepted", "accepted"]


def test_next_round_is_blocked_if_conflicts_were_left_unresolved(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])})
    round_id, _ = eng.play_round(cid)
    with conn:  # simulate corrupted state: a held action in a finished round
        conn.execute("INSERT INTO actions(round_id, character_id, operation_id, action_type, status)"
                     " VALUES (?, ?, 'x', 'use', 'pending_gm')", (round_id, a))
    with pytest.raises(RuntimeError, match="неразрешённые"):
        eng.play_round(cid)


# ---- configuration, limits, repeats ------------------------------------------------
def test_ai_character_without_decider_is_a_config_error(conn):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([])})   # Борис is not human and has no decider
    with pytest.raises(EngineConfigError, match="Борис"):
        eng.play_round(cid)


def test_per_character_action_cap(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=100, max_actions_per_round=3)
    lines = iter(["Добрый вечер, служивый, как служба?", "Говорят, в городе неспокойно.",
                  "Откуда взялся этот посыльный?", "Я бы не отказался от кружки эля.",
                  "Кто-нибудь видел, что здесь случилось?", "Мне пора, до встречи на рассвете.",
                  "Лучше бы нам держаться вместе.", "Надеюсь, дождь не начнётся снова."])
    talker = lambda req: act("talk", "стражник", next(lines))
    eng = RoundEngine(conn, {a: talker, b: talker})
    round_id, status = eng.play_round(cid)
    assert status == "done"
    per_char = [conn.execute("SELECT COUNT(*) FROM actions WHERE character_id = ?", (c,)).fetchone()[0] for c in (a, b)]
    assert per_char == [3, 3]


def test_repeating_own_post_is_retried_then_turned_into_wait(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    seen = []

    def repeater(req):
        seen.append((req.attempt, req.last_error))
        return act("examine", "дверь", "Я внимательно смотрю на эту дверь.")

    eng = RoundEngine(conn, {a: repeater, b: scripted([])})
    eng.play_round(cid)
    a_rows = [x for x in actions(conn) if x["character_id"] == a]
    assert a_rows[0]["status"] == "accepted"
    assert any(x["action_type"] == "wait" and x["note"] == "duplicate_post" for x in a_rows)
    assert any(attempt == 1 and "повторяешь" in err for attempt, err in seen)


def test_similar_long_posts_count_as_repeat_but_short_different_ones_do_not(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    replies = [
        "Я осторожно подхожу к двери и прислушиваюсь к звукам.",
        "Я осторожно подхожу к двери и прислушиваюсь к звукам!",   # near duplicate: rejected, retried
        "Нет",                                                    # short and different: fine
    ]

    def decider(req):
        return act("talk", "стражник", replies.pop(0)) if replies else act("end_turn")

    eng = RoundEngine(conn, {a: decider, b: scripted([])})
    eng.play_round(cid)
    posts = [x["post"] for x in actions(conn) if x["character_id"] == a and x["post"]]
    assert posts == ["Я осторожно подхожу к двери и прислушиваюсь к звукам.", "Нет"]


# ---- visibility ---------------------------------------------------------------------
def test_whisper_is_visible_only_to_addressee_and_gm(conn):
    cid, (a, b, c) = make_campaign(conn, names=("Ана", "Борис", "Вера"))
    eng = RoundEngine(conn, {a: scripted([act("talk", "Борис", "Шёпотом: у меня есть план.", private=True)]),
                             b: scripted([]), c: scripted([])})
    eng.play_round(cid)
    text = "Шёпотом: у меня есть план."
    assert text in bodies(conn, cid, viewer=a) and text in bodies(conn, cid, viewer=b)
    assert text not in bodies(conn, cid, viewer=c)
    assert text in bodies(conn, cid)                                   # game master view

    prov = FakeProvider.cycle([act("end_turn")], name="p")
    router = ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=lambda s: None)
    round_id = eng.current_round(cid) or conn.execute("SELECT id FROM rounds").fetchone()
    rid = conn.execute("SELECT id FROM rounds").fetchone()[0]
    from roleplay.engine import DecisionRequest
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 99, c, 4))
    assert text not in prov.calls[0]["messages"][0].content
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 100, b, 4))
    assert text in prov.calls[1]["messages"][0].content


def test_character_prompt_shows_own_actions_and_outcome(conn):
    cid, (a, b) = make_campaign(conn)
    prov = FakeProvider.cycle([act("end_turn")], name="p")
    router = ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=lambda s: None)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "Беру ключ.")]), b: scripted([act("use", "ключ", "Нет, мой!")])},
                      dice=ScriptedDice({a: 4, b: 17}))
    round_id = eng.start_round(cid)
    while eng.step(round_id).status == "acted":
        pass
    from roleplay.engine import DecisionRequest
    ModelDecider(router)(DecisionRequest(cid, round_id, 1, 50, a, 2))
    prompt = prov.calls[0]["messages"][0].content
    assert "проиграл спор" in prompt and "Беру ключ." in prompt


# ---- repeated actions, thoughts vs. speech ----------------------------------------------
def test_same_action_on_same_target_twice_in_a_round_is_rejected(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    seen = []
    replies = [act("examine", "Свёрток", "Я осматриваю свёрток со всех сторон."),
               act("examine", "свёрток", "Бросаю второй, куда более внимательный взгляд на находку.")]

    def decider(req):
        seen.append((req.attempt, req.last_error))
        return replies[0] if len(seen) == 1 else replies[1] if len(seen) <= 3 else act("end_turn")

    eng = RoundEngine(conn, {a: decider, b: scripted([])})
    eng.play_round(cid)
    a_rows = [x for x in actions(conn) if x["character_id"] == a]
    assert a_rows[0]["status"] == "accepted"
    assert any(x["action_type"] == "wait" and x["note"] == "duplicate_action" for x in a_rows)
    assert any(attempt == 1 and "уже делал" in err for attempt, err in seen if err)


def test_same_action_on_a_different_target_is_fine_and_talk_is_not_limited(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=4)
    eng = RoundEngine(conn, {a: scripted([act("examine", "дверь", "Смотрю на дверь."), act("examine", "окно", "Смотрю в окно."),
                                           act("talk", "стражник", "Здравствуйте."), act("talk", "стражник", "Как служба?")]),
                             b: scripted([])})
    eng.play_round(cid)
    assert [x["note"] for x in actions(conn) if x["character_id"] == a and x["action_type"] != "end_turn"] == ["", "", "", ""]


def test_character_prompt_separates_speech_from_thoughts(conn):
    cid, (a, b) = make_campaign(conn)
    prov = FakeProvider.cycle([act("end_turn")], name="p")
    router = ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=lambda s: None)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])})
    rid = eng.start_round(cid)
    from roleplay.engine import DecisionRequest
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 90, a, 4))
    system = prov.calls[0]["system"]
    assert "Мысли, чувства, воспоминания и секреты в post не пиши" in system and '"intent"' in system
