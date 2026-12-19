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
