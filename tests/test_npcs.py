import json

import pytest

from roleplay.agents import GameMaster, parse_gm_full
from roleplay.ai import FakeProvider, ModelRef, ModelRouter
from roleplay.db import repo
from roleplay.engine import DecisionRequest, ModelDecider, RoundEngine
from tests.conftest import ScriptedDice, act, make_campaign, scripted


def reply(scene="Глава.", **extra):
    return json.dumps({"scene": scene, "changes": ["мир изменился"], **extra}, ensure_ascii=False)


def gm_game(conn, gm_script, deciders, **kw):
    prov = FakeProvider(gm_script, name="gm")
    router = ModelRouter(conn, {"gm": prov}, ModelRef("gm", "m"), sleep=lambda s: None)
    return prov, RoundEngine(conn, deciders, narrator=GameMaster(router), **kw)


def add_orn(conn, cid, **kw):
    fields = dict(aliases="десятник, десятник стражи, капитан стражи", role="десятник стражи",
                  description="Усатый десятник с алебардой.", goals="закрыть дело тихо",
                  secrets="получил приказ списать убийство на драку", personality="грубоватый", status="active")
    fields.update(kw)
    return repo.add_npc(conn, cid, "Орн Калдер", **fields)


# ---- registry ------------------------------------------------------------------------
def test_find_npc_by_name_alias_and_phrase(conn):
    cid, _ = make_campaign(conn)
    npc = add_orn(conn, cid)
    for text in ("Орн Калдер", "орн калдер", "Десятник", "десятник стражи", "капитан стражи у ворот"):
        assert repo.find_npc(conn, cid, text)["id"] == npc
    assert repo.find_npc(conn, cid, "стражник") is None and repo.find_npc(conn, cid, "") is None


def test_npc_validation_and_updates(conn):
    cid, _ = make_campaign(conn)
    npc = add_orn(conn, cid)
    repo.update_npc(conn, npc, status="dead", location="на мостовой")
    assert repo.get_npc(conn, npc)["status"] == "dead"
    with pytest.raises(ValueError):
        repo.update_npc(conn, npc, status="сбежал")
    with pytest.raises(ValueError):
        repo.add_npc(conn, cid, "X", colour="red")


# ---- dice conflicts over NPCs: variants of a name are one NPC ---------------------------------
def test_alias_variants_of_a_registered_npc_are_one_contest(conn):
    cid, (a, b) = make_campaign(conn)
    add_orn(conn, cid)
    eng = RoundEngine(conn, {a: scripted([act("talk", "десятник", "Господин десятник!")]),
                             b: scripted([act("talk", "Десятник стражи", "Командир, послушайте!")])},
                      dice=ScriptedDice({a: 4, b: 16}))
    round_id, _ = eng.play_round(cid)
    conflicts = eng.conflicts(round_id)
    assert len(conflicts) == 1 and conflicts[0]["target"] == "Орн Калдер" and conflicts[0]["winner"] == "Борис"
    assert any("«Орн Калдер»" in p["body"] for p in repo.feed(conn, cid) if p["body"].startswith("🎲"))


def test_unregistered_name_variants_are_merged_but_different_people_are_not(conn):
    cid, (a, b, c) = make_campaign(conn, names=("Ана", "Борис", "Вера"))
    eng = RoundEngine(conn, {a: scripted([act("talk", "незнакомец", "Эй, вы!")]),
                             b: scripted([act("talk", "Незнакомец в плаще", "Стойте!")]),
                             c: scripted([act("talk", "стражник", "Служивый!")])},
                      dice=ScriptedDice({a: 5, b: 15, c: 10}))
    round_id, _ = eng.play_round(cid)
    conflicts = eng.conflicts(round_id)
    assert len(conflicts) == 1 and {e["name"] for e in conflicts[0]["entries"]} == {"Ана", "Борис"}


def test_npcs_do_not_take_turns(conn):
    cid, (a, b) = make_campaign(conn)
    add_orn(conn, cid)
    eng = RoundEngine(conn, {a: scripted([]), b: scripted([])})   # no decider for the NPC, and none is needed
    _, status = eng.play_round(cid)
    assert status == "done" and conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 2


# ---- what the master knows and decides --------------------------------------------------------
def test_master_gets_full_npc_sheets_including_hidden_ones(conn):
    cid, (a, b) = make_campaign(conn)
    add_orn(conn, cid)
    repo.add_npc(conn, cid, "Человек в плаще", status="hidden", secrets="убил посыльного", goals="скрыться")
    prov, eng = gm_game(conn, [reply()], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    user = prov.calls[0]["messages"][0].content
    assert "Орн Калдер" in user and "получил приказ списать убийство на драку" in user
    assert "Человек в плаще [hidden" in user and "убил посыльного" in user
    assert "Внутренний мир (НЕ озвучивать)" in user
    assert "NPC (действующие лица): они не ходят по раундам" in prov.calls[0]["system"]


def test_characters_see_only_the_visible_side_of_active_npcs(conn):
    cid, (a, b) = make_campaign(conn)
    add_orn(conn, cid)
    repo.add_npc(conn, cid, "Человек в плаще", status="hidden", description="Фигура в плаще.", secrets="убийца")
    prov, eng = gm_game(conn, [reply()], {a: scripted([]), b: scripted([])})
    eng.start_round(cid)
    char_prov = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char_prov}, ModelRef("c", "m"), sleep=lambda s: None)
    rid = eng.current_round(cid)["id"]
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 70, a, 3))
    prompt = char_prov.calls[0]["messages"][0].content
    assert "Орн Калдер: десятник стражи. Усатый десятник с алебардой." in prompt
    for secret in ("закрыть дело тихо", "получил приказ", "грубоватый", "Человек в плаще", "убийца"):
        assert secret not in prompt                                  # goals, secrets, hidden NPCs stay with the master


def test_master_can_introduce_new_npcs_and_change_status(conn):
    cid, (a, b) = make_campaign(conn)
    hidden = repo.add_npc(conn, cid, "Человек в плаще", aliases="незнакомец", status="hidden")
    add_orn(conn, cid)
    chapter = reply("Из тумана выходит человек.",
                    new_npcs=[{"name": "Старуха Ильма", "role": "гадалка", "description": "Седая женщина с картами",
                               "goals": "продать предсказание", "aliases": ["гадалка", "старуха"]},
                              {"name": "Орн Калдер", "role": "уже есть"},      # a duplicate is ignored
                              {"role": "без имени"}],                          # garbage is ignored
                    npc_updates=[{"name": "Незнакомец", "status": "active", "location": "у амбара"},
                                 {"name": "Орн Калдер", "status": "dead"},
                                 {"name": "Никто", "status": "gone"}])
    prov, eng = gm_game(conn, [chapter], {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    names = {n["name"]: n for n in repo.list_npcs(conn, cid)}
    assert names["Старуха Ильма"]["status"] == "active" and "гадалка" in names["Старуха Ильма"]["aliases"]
    assert names["Орн Калдер"]["role"] == "десятник стражи" and names["Орн Калдер"]["status"] == "dead"
    assert repo.get_npc(conn, hidden)["status"] == "active" and repo.get_npc(conn, hidden)["location"] == "у амбара"
    assert len(names) == 3


def test_parse_gm_full_is_tolerant():
    r = parse_gm_full('{"scene": "Сцена.", "summary": "Кратко.", "new_npcs": "не список", "npc_updates": [1, {"name": "А", "status": "сбежал"}]}')
    assert (r.scene, r.summary, r.notes) == ("Сцена.", "Кратко.", None)
    assert r.new_npcs == [] and r.npc_updates == [{"name": "А"}]       # a bad status is dropped, not trusted
    many = parse_gm_full(json.dumps({"scene": "x", "new_npcs": [{"name": f"N{i}"} for i in range(9)]}))
    assert len(many.new_npcs) == 3


def test_summary_is_stored_and_shown_to_characters(conn):
    cid, (a, b) = make_campaign(conn)
    prov, eng = gm_game(conn, [reply("Глава 1.", summary="Нашли тело, стража оцепила улицу.")],
                        {a: scripted([]), b: scripted([])})
    eng.play_round(cid)
    assert repo.get_world(conn, cid, "story_summary") == "Нашли тело, стража оцепила улицу."
    char_prov = FakeProvider.cycle([act("end_turn")], name="c")
    router = ModelRouter(conn, {"c": char_prov}, ModelRef("c", "m"), sleep=lambda s: None)
    rid = conn.execute("SELECT id FROM rounds").fetchone()[0]
    ModelDecider(router)(DecisionRequest(cid, rid, 1, 80, a, 3))
    assert "Краткое содержание предыдущих событий: Нашли тело" in char_prov.calls[0]["messages"][0].content


def test_stagnation_adds_a_push_to_the_next_chapter(conn):
    cid, (a, b) = make_campaign(conn, ap_per_round=3)

    wording = {1: ["Пристально смотрю в окно.", "Иду в сторону переулка.", "Рассматриваю стол."],
               2: ["Снова изучаю оконную раму, ищу царапины.", "Крадусь вдоль стены к тому проходу.", "Ощупываю столешницу в поисках тайников."],
               3: ["Заглядываю за занавеску у окна, не мелькнёт ли тень.", "Сворачиваю в тесный проулок между домами.", "Переворачиваю кружки на столе одну за другой."]}

    def same_things(round_no):   # the same targets every round, but different words (the repeat guard)
        w = wording[round_no]
        return scripted([act("examine", "окно", w[0]), act("move", "переулок", w[1]), act("examine", "стол", w[2])])

    prov, eng = gm_game(conn, [reply("Г1."), reply("Г2."), reply("Г3.")], {a: same_things(1), b: same_things(1)})
    eng.play_round(cid)
    eng.deciders = {a: same_things(2), b: same_things(2)}
    eng.play_round(cid)
    eng.deciders = {a: same_things(3), b: same_things(3)}
    eng.play_round(cid)
    assert "ВНИМАНИЕ" not in prov.calls[1]["messages"][0].content    # one finished round: nothing to compare yet
    assert "ВНИМАНИЕ" in prov.calls[2]["messages"][0].content        # two rounds of the same things
    assert "введи новое событие" in prov.calls[0]["system"]
