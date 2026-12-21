import json

import pytest

from roleplay.db import connect, repo


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


def make_campaign(conn, names=("Ана", "Борис"), **settings):
    cid = repo.create_campaign(conn, "Тест", settings)
    ids = [repo.add_character(conn, cid, n) for n in names]
    return cid, ids


def act(type_, target="", post="", intent="", **extra):
    return json.dumps(
        {"action_type": type_, "target": target, "post": post, "intent": intent, **extra},
        ensure_ascii=False,
    )


def scripted(replies):
    """Decider returning replies in order, then end_turn forever."""
    items = list(replies)

    def decider(req):
        return items.pop(0) if items else act("end_turn")

    return decider


@pytest.fixture
def stub():
    from tests.stub_server import Stub
    s = Stub()
    s.start()
    yield s
    s.stop()


def gemini_reply(text, prompt=10, out=5, thoughts=0, finish="STOP"):
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": thoughts},
    }


class ScriptedDice:
    """Dice with predefined rolls per character id. A list is consumed in order,
    the last value repeats; a plain number is always rolled."""

    def __init__(self, rolls):
        self.rolls = {k: list(v) if isinstance(v, (list, tuple)) else [v] for k, v in rolls.items()}
        self.calls = []

    def roll(self, *, character_id, **ctx):
        self.calls.append((character_id, ctx))
        queue = self.rolls[character_id]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def add_penguinni(conn, campaign_id):
    """The stand-in for a live player: marked human, so the engine waits for her via submit_action."""
    from roleplay.cast import PENGUINNI
    return repo.add_character(conn, campaign_id, **PENGUINNI)
