import json

import pytest

from roleplay.db import repo
from roleplay.engine import HumanDriver, RoundEngine
from roleplay.play import ParseError, QuitGame, TerminalPlayer, parse_line
from tests.conftest import act, add_penguinni, make_campaign, scripted


def action(line):
    kind, payload = parse_line(line)
    assert kind == "action"
    return payload


# ---- parsing ---------------------------------------------------------------------------------
def test_talk_examine_use_with_text_and_intent():
    assert action("talk Грим: Хозяин, что случилось?") == {
        "action_type": "talk", "target": "Грим", "post": "Хозяин, что случилось?", "intent": ""}
    assert action("examine тело")["target"] == "тело"
    got = action("use ключ: беру | хочу открыть сундук")
    assert (got["action_type"], got["target"], got["post"], got["intent"]) == ("use", "ключ", "беру", "хочу открыть сундук")
    assert action("move переулок: иду тихо")["post"] == "иду тихо"
    assert action("explore")["target"] == "" and action("complex взломать замок: аккуратно")["target"] == "взломать замок"


def test_russian_aliases_and_case():
    assert action("Говорю Грим: привет")["action_type"] == "talk"
    assert action("осматриваю тело")["action_type"] == "examine"
    assert action("беру ключ")["action_type"] == "use"
    assert action("ИДУ переулок")["action_type"] == "move"
    assert action("жду") == {"action_type": "wait"} and action("конец") == {"action_type": "end_turn"}
    assert action("end") == {"action_type": "end_turn"}


def test_whisper_and_commands():
    assert action("/w Борис: тихо, слушай") == {"action_type": "talk", "target": "Борис", "post": "тихо, слушай", "private": True}
    for name in ("who", "me", "chapter", "help", "quit"):
        assert parse_line(f"/{name}") == ("command", (name, ""))


@pytest.mark.parametrize("line", ["", "танцую", "talk", "talk Грим", "talk : привет", "examine", "/w Грим", "/w : текст", "/nope"])
def test_bad_lines_are_explained(line):
    with pytest.raises(ParseError):
        parse_line(line if line else "танцую")


# ---- the terminal player -----------------------------------------------------------------------
def scripted_input(lines):
    it = iter(lines)
    return lambda prompt: next(it)


def setup(conn, **settings):
    cid, (a,) = make_campaign(conn, names=("Ана",), **settings)
    pen = add_penguinni(conn, cid)
    repo.add_npc(conn, cid, "Грим", role="трактирщик", description="Грузный трактирщик.", status="active",
                 goals="СЕКРЕТНАЯ ЦЕЛЬ")
    return cid, a, pen


def test_player_shows_chapter_help_and_returns_json(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])}, narrator=lambda ctx: "Над портом туман.")
    round_id = eng.start_round(cid)
    out = []
    player = TerminalPlayer(conn, pen, input_fn=scripted_input(["", "/help", "/who", "/me", "/chapter", "бред", "talk Грим: Привет!"]),
                            output=out.append)
    raw = player(eng.decision_request(round_id, pen))
    text = "\n".join(out)
    assert json.loads(raw) == {"action_type": "talk", "target": "Грим", "post": "Привет!", "intent": ""}
    assert "=== Глава 1 ===" in text and "Над портом туман." in text and "очки действий: 4" in text
    assert "Как ходить" in text and "Грим [NPC]: трактирщик. Грузный трактирщик." in text
    assert "СЕКРЕТНАЯ ЦЕЛЬ" not in text                                   # NPC secrets never reach the player
    assert "Секреты: " in text and "Не понял: неизвестное действие «бред»" in text and "ходят остальные" in text


def test_player_quits_cleanly_on_quit_and_on_eof(conn):
    cid, a, pen = setup(conn)
    eng = RoundEngine(conn, {a: scripted([])})
    round_id = eng.start_round(cid)
    with pytest.raises(QuitGame):
        TerminalPlayer(conn, pen, input_fn=scripted_input(["/quit"]), output=lambda t: None)(eng.decision_request(round_id, pen))

    def eof(prompt):
        raise EOFError

    with pytest.raises(QuitGame):
        TerminalPlayer(conn, pen, input_fn=eof, output=lambda t: None)(eng.decision_request(round_id, pen))


def test_player_sees_only_what_the_character_may_see_and_only_new_posts_later(conn):
    cid, a, pen = setup(conn)
    boris = repo.add_character(conn, cid, "Борис")
    eng = RoundEngine(conn, {a: scripted([]), boris: scripted([])})
    round_id = eng.start_round(cid)
    with conn:
        repo.add_post(conn, cid, round_id, "Публичная реплика Аны.", author_id=a)
        repo.add_post(conn, cid, round_id, "Шёпот Ана-Борису.", author_id=a, visibility="restricted", viewers={boris})
        repo.add_post(conn, cid, round_id, "Шёпот Пингвинни.", author_id=a, visibility="restricted", viewers={pen})
    out = []
    player = TerminalPlayer(conn, pen, input_fn=scripted_input(["wait", "wait"]), output=out.append)
    player(eng.decision_request(round_id, pen))
    first = "\n".join(out)
    assert "Публичная реплика Аны." in first and "Шёпот Пингвинни." in first and "Шёпот Ана-Борису." not in first
    out.clear()
    with conn:
        repo.add_post(conn, cid, round_id, "Новая реплика.", author_id=a)
    player(eng.decision_request(round_id, pen))
    second = "\n".join(out)
    assert "Новая реплика." in second and "Публичная реплика Аны." not in second   # only what is new


def test_player_whisper_and_result_of_the_last_action(conn):
    cid, a, pen = setup(conn, ap_per_round=1)
    eng = RoundEngine(conn, {a: scripted([act("end_turn")])})
    round_id = eng.start_round(cid)
    out = []
    player = TerminalPlayer(conn, pen, input_fn=scripted_input(["/w Ана: секрет", "explore подвал"]), output=out.append)
    raw = player(eng.decision_request(round_id, pen))
    assert json.loads(raw)["private"] is True and json.loads(raw)["target"] == "Ана"
    eng.submit_action(round_id, pen, "{\"action_type\": \"explore\", \"target\": \"подвал\"}")   # costs 2, has 1 AP
    out.clear()
    player(eng.decision_request(round_id, pen))
    assert "Ваше последнее действие: explore «подвал»: отклонено: не хватило очков" in "\n".join(out)


def test_a_person_plays_a_whole_round_through_the_human_path(conn):
    cid, a, pen = setup(conn, ap_per_round=2)
    eng = RoundEngine(conn, {a: scripted([act("examine", "дверь", "Ана смотрит на дверь.")])})
    out = []
    player = TerminalPlayer(conn, pen, input_fn=scripted_input(["examine сундук: Ковыряюсь в сундуке.", "end"]),
                            output=out.append)
    round_id, status = HumanDriver(eng, {pen: player}).play_round(cid)
    assert status == "done"
    assert "Ковыряюсь в сундуке." in [p["body"] for p in repo.feed(conn, cid)]
    assert pen not in eng.deciders
