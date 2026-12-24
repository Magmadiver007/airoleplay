import json

from roleplay.agents import GameMaster, LENGTHS, STYLE_PRESETS, style_text
from roleplay.ai import FakeProvider, ModelRef, ModelRouter
from roleplay.db import repo
from roleplay.engine import DecisionRequest, ModelDecider, RoundEngine
from tests.conftest import ScriptedDice, act, make_campaign, scripted


def chapter_reply(text):
    return json.dumps({"scene": text, "notes": "заметки", "changes": ["мир изменился"]}, ensure_ascii=False)


def make_router(conn, script, name="p"):
    prov = FakeProvider(script, name=name)
    return prov, ModelRouter(conn, {name: prov}, ModelRef(name, "m"), sleep=lambda s: None)


def play(conn, cid, gm_script, deciders, **kw):
    prov, router = make_router(conn, gm_script)
    eng = RoundEngine(conn, deciders, narrator=GameMaster(router), **kw)
    return prov, eng


# ---- chapters ------------------------------------------------------------------------
def test_round_start_post_is_a_chapter(conn):
    cid, (a, b) = make_campaign(conn)
    prov, eng = play(conn, cid, [chapter_reply("Первая глава.")], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    assert [c["body"] for c in repo.chapters(conn, cid)] == ["Первая глава."]
    dice_free = [p for p in repo.feed(conn, cid) if p["is_chapter"]]
    assert len(dice_free) == 1 and dice_free[0]["kind"] == "gm"


def test_chapter_retells_previous_round_with_successes_and_failures(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1, narration_style="noir", narration_length="short")
    prov, eng = play(
        conn, cid, [chapter_reply("Глава 1."), chapter_reply("Глава 2.")],
        {a: scripted([act("use", "ключ", "Хватаю ключ.", intent="Хочу открыть сундук")]),
         b: scripted([act("use", "ключ", "Ключ мой!"), act("examine", "дверь")])},
        dice=ScriptedDice({a: 17, b: 4}))
    eng.play_round(cid)
    eng.play_round(cid)
    system, user = prov.calls[1]["system"], prov.calls[1]["messages"][0].content
    assert "Хватаю ключ." in user and "итог: успех" in user                 # winner
    assert "Ключ мой!" in user and "ПРОВАЛ: его опередил соперник" in user   # loser
    assert "тайное намерение (знаешь только ты): Хочу открыть сундук" in user
    assert "[Глава 1] Глава 1." in user                                       # the book so far
    assert "Не упоминай игровую механику" in system
    assert STYLE_PRESETS["noir"] in system and LENGTHS["short"] in system
    assert "Победил Ана" in user or "победил Ана" in user                      # dice facts as plot facts


def test_not_enough_ap_is_reported_as_failure_and_waits_are_not(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1)
    prov, eng = play(conn, cid, [chapter_reply("Г1."), chapter_reply("Г2.")],
                     {a: scripted([act("explore", "подвал", "Лезу в подвал.")]), b: lambda r: act("wait")})
    eng.play_round(cid)
    eng.play_round(cid)
    user = prov.calls[1]["messages"][0].content
    assert "ПРОВАЛ: не хватило сил и времени" in user and "wait" not in user.split("Протокол")[1].split("Итоги")[0]


def test_narration_style_presets_and_free_text():
    assert style_text({"narration_style": "epic"}) == STYLE_PRESETS["epic"]
    assert style_text({}) == STYLE_PRESETS["book"]
    assert style_text({"narration_style": "в духе Чехова: неторопливо и с иронией"}) == "в духе Чехова: неторопливо и с иронией"


def test_free_text_style_and_default_length_reach_the_prompt(conn):
    cid, (a, b) = make_campaign(conn, narration_style="как радиоспектакль, со звуками в скобках")
    prov, eng = play(conn, cid, [chapter_reply("Г1.")], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    system = prov.calls[0]["system"]
    assert "как радиоспектакль, со звуками в скобках" in system and LENGTHS["medium"] in system


# ---- what characters see ---------------------------------------------------------------------
def test_characters_get_chapters_and_this_rounds_events_not_old_raw_posts(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=1)
    gm_prov, eng = play(conn, cid, [chapter_reply("Глава о ключе."), chapter_reply("Глава о двери.")],
                        {a: scripted([act("examine", "ключ", "Старая реплика про ключ.")]),
                         b: scripted([act("examine", "стол", "Реплика Бориса про стол.")])})
    eng.play_round(cid)                       # round 1 is over
    eng.start_round(cid)                      # round 2 has just started: new chapter, nobody acted yet
    char_prov = FakeProvider.cycle([act("end_turn")], name="c")
    char_router = ModelRouter(conn, {"c": char_prov}, ModelRef("c", "m"), sleep=lambda s: None)
    rid = eng.current_round(cid)["id"]
    ModelDecider(char_router)(DecisionRequest(cid, rid, 2, 50, a, 1))
    prompt = char_prov.calls[0]["messages"][0].content
    assert "[Глава 1] Глава о ключе." in prompt and "[Глава 2] Глава о двери." in prompt
    assert "Старая реплика про ключ." not in prompt and "Реплика Бориса про стол." not in prompt


def test_events_of_the_current_round_are_visible_but_whispers_stay_private(conn):
    cid, (a, b, c) = make_campaign(conn, names=("Ана", "Борис", "Вера"), ap_per_round=3)
    gm_prov, eng = play(conn, cid, [chapter_reply("Глава.")],
                        {a: scripted([act("talk", "Борис", "Борис, у меня шёпотом новость.", private=True),
                                      act("examine", "стол", "Ана осматривает стол.")]),
                         b: scripted([]), c: scripted([])})
    round_id = eng.start_round(cid)
    while eng.step(round_id).status == "acted":
        pass
    char_prov = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char_prov}, ModelRef("c", "m"), sleep=lambda s: None)
    dec = ModelDecider(router)
    dec(DecisionRequest(cid, round_id, 1, 90, c, 1))
    dec(DecisionRequest(cid, round_id, 1, 91, b, 1))
    vera, boris = (call["messages"][0].content for call in char_prov.calls)
    assert "Ана осматривает стол." in vera and "у меня шёпотом новость" not in vera
    assert "у меня шёпотом новость" in boris


# ---- dice conflicts over NPCs only --------------------------------------------------------------
def test_two_characters_talking_to_the_same_character_do_not_roll_dice(conn):
    cid, (a, b, c) = make_campaign(conn, names=("Ана", "Борис", "Вера"))
    eng = RoundEngine(conn, {a: scripted([act("talk", "Вера", "Вера, привет!")]),
                             b: scripted([act("talk", "вера", "Вера, поговорим?")]), c: scripted([])})
    round_id, _ = eng.play_round(cid)
    assert eng.conflicts(round_id) == []
    assert all(r["status"] == "accepted" for r in conn.execute("SELECT status FROM actions WHERE action_type = 'talk'"))


# ---- chapters are public: secrets stay out of the public part of the prompt ----------------
def test_master_prompt_separates_public_cast_from_inner_world(conn):
    cid, (a, b) = make_campaign(conn)
    with conn:
        conn.execute("UPDATE characters SET secrets = 'Тайно должен денег ростовщику', goals = 'добыть монету', bio = 'Наёмник.' WHERE id = ?", (a,))
    prov, eng = play(conn, cid, [chapter_reply("Г1.")], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    system, user = prov.calls[0]["system"], prov.calls[0]["messages"][0].content
    public, inner = user.split("Внутренний мир участников")
    assert "Наёмник." in public and "ростовщику" not in public and "добыть монету" not in public
    assert "ростовщику" in inner and "НЕ озвучивать" in inner[:80]
    assert "ГЛАВА ПУБЛИЧНА" in system and "никогда не озвучивай" in system


def test_penguinni_is_described_as_a_person():
    from roleplay.cast import PENGUINNI
    assert "человек, не птица" in PENGUINNI["bio"] and PENGUINNI["is_human"] is True


def test_character_is_warned_about_its_own_habits(conn):
    cid, (a, b) = make_campaign(conn)
    rid = conn.execute("INSERT INTO rounds(campaign_id, number) VALUES (?, 1)", (cid,)).lastrowid
    with conn:
        for i in range(5):
            conn.execute("INSERT INTO actions(round_id, character_id, operation_id, action_type, post, status)"
                         " VALUES (?, ?, ?, 'examine', ?, 'accepted')",
                         (rid, a, f"h{i}", f"Хватит с меня этого шарфа, тема {i}. Я кутаюсь в шарф."))
    prov = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": prov}, ModelRef("c", "m"), sleep=lambda s: None)
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 60, a, 3))
    prompt = prov.calls[0]["messages"][0].content
    assert "Ты повторяешься" in prompt and "хватит с" in prompt and "шарф" in prompt
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 61, b, 3))     # another character has no such history
    assert "Ты повторяешься" not in prov.calls[1]["messages"][0].content
