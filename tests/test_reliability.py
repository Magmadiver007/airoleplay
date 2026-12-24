"""Budget, crash recovery and transactional safety."""
import pytest

from roleplay.ai import (
    BudgetExceeded, FakeProvider, Message, ModelRef, ModelRouter, TransientProviderError,
)
from roleplay.db import connect, repo
from roleplay.engine import ModelDecider, RoundEngine
from tests.conftest import ScriptedDice, act, make_campaign, scripted

MSG = [Message("user", "hi")]


def router(conn, provider, **kw):
    return ModelRouter(conn, {"p": provider}, ModelRef("p", "m"), sleep=lambda s: None, **kw)


# ---- budget -----------------------------------------------------------------------
def test_call_limit_is_checked_before_every_retry(conn):
    cid, _ = make_campaign(conn, max_calls_per_round=2)
    with conn:
        conn.execute("INSERT INTO rounds(id, campaign_id, number) VALUES (1, ?, 1)", (cid,))
    prov = FakeProvider([TransientProviderError("a"), TransientProviderError("b"), "never reached"])
    with pytest.raises(BudgetExceeded):
        router(conn, prov, max_retries=5).complete(
            role="x", system="s", messages=MSG, operation_id="op", campaign_id=cid, round_id=1)
    assert len(prov.calls) == 2           # a single complete() could not overshoot the limit


def test_max_cost_needs_a_known_price(conn):
    cid, _ = make_campaign(conn, max_cost=1.0)
    prov = FakeProvider.cycle(["x"], name="p")
    with pytest.raises(BudgetExceeded, match="не настроена цена"):
        router(conn, prov).complete(role="x", system="s", messages=MSG, operation_id="1", campaign_id=cid)
    assert prov.calls == []               # nothing was sent
    priced = router(conn, prov, prices={("p", "m"): (1.0, 1.0)})
    assert priced.complete(role="x", system="s", messages=MSG, operation_id="2", campaign_id=cid) == "x"


def test_unknown_price_is_fine_when_there_is_no_cost_limit(conn):
    cid, _ = make_campaign(conn)
    prov = FakeProvider.cycle(["x"], name="p")
    assert router(conn, prov).complete(role="x", system="s", messages=MSG, operation_id="1", campaign_id=cid) == "x"


# ---- dice results survive restarts, failures roll back ------------------------------------
def _conflict_game(conn, dice):
    cid, (a, b) = make_campaign(conn)
    eng = RoundEngine(conn, {a: scripted([act("use", "ключ", "Беру ключ.")]),
                             b: scripted([act("use", "ключ", "Нет, мой!")])}, dice=dice)
    return cid, a, b, eng


def test_resolved_conflict_is_not_recomputed_after_restart(tmp_path):
    path = str(tmp_path / "g.db")
    conn = connect(path)
    cid, a, b, eng = _conflict_game(conn, ScriptedDice({1: 15, 2: 8}))
    round_id, _ = eng.play_round(cid)
    before = eng.conflicts(round_id)
    posts_before = [p["body"] for p in repo.feed(conn, cid)]
    conn.close()

    conn2 = connect(path)                       # restart; this dice would give the opposite result
    eng2 = RoundEngine(conn2, {a: scripted([]), b: scripted([])}, dice=ScriptedDice({1: 1, 2: 20}))
    assert eng2.step(round_id).status == "done"
    eng2._close_round(eng2._round(round_id), "again")       # even a repeated close changes nothing
    assert eng2.conflicts(round_id) == before
    assert [p["body"] for p in repo.feed(conn2, cid)] == posts_before
    assert conn2.execute("SELECT COUNT(*) FROM conflicts").fetchone()[0] == 1


def test_failure_in_the_middle_of_resolution_leaves_nothing_half_done(conn):
    class ExplodingDice:
        def __init__(self):
            self.armed = True
            self.calls = 0

        def roll(self, *, character_id, **ctx):
            self.calls += 1
            if self.armed and self.calls == 2:
                raise RuntimeError("crash while rolling")
            return {1: 15, 2: 8}[character_id]

    dice = ExplodingDice()
    cid, a, b, eng = _conflict_game(conn, dice)
    round_id = eng.start_round(cid)
    with pytest.raises(RuntimeError, match="crash"):
        eng.run_action_phase(round_id)
    # everything rolled back: no conflict, nothing published, round still open, actions still held
    assert conn.execute("SELECT COUNT(*) FROM conflicts").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM rounds WHERE id = ?", (round_id,)).fetchone()[0] == "action"
    assert sorted(r[0] for r in conn.execute("SELECT status FROM actions WHERE action_type = 'use'")) == ["pending_gm"] * 2
    assert all(p["kind"] == "gm" for p in repo.feed(conn, cid))
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'round_finished'").fetchone()[0] == 0

    dice.armed = False                           # the retry resolves it exactly once
    assert eng.run_action_phase(round_id) == "done"
    assert conn.execute("SELECT COUNT(*) FROM conflicts").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM events WHERE type = 'round_finished'").fetchone()[0] == 1


# ---- crash between "model answered" and "action applied" -------------------------------------
def test_crash_after_model_reply_does_not_cost_a_second_model_call(conn):
    cid, (a,) = make_campaign(conn, names=("Ана",))
    prov = FakeProvider.cycle([act("examine", "дверь", "Смотрю на дверь.")], name="p")
    rt = router(conn, prov)
    eng = RoundEngine(conn, {a: ModelDecider(rt)})
    round_id = eng.start_round(cid)

    real_apply = eng._apply
    def crash(*args, **kwargs):
        raise RuntimeError("power cut")
    eng._apply = crash
    with pytest.raises(RuntimeError, match="power cut"):
        eng.step(round_id)
    assert len(prov.calls) == 1 and conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 0

    eng2 = RoundEngine(conn, {a: ModelDecider(rt)})          # "restart"
    assert eng2.step(round_id).status == "acted"
    assert len(prov.calls) == 1                                # the saved reply was reused
    assert repo.get_state(conn, a)["ap"] == 3                  # AP spent exactly once
    assert [p["body"] for p in repo.round_posts(conn, cid, round_id)] == ["Смотрю на дверь."]


def test_retry_pause_gets_random_jitter(conn):
    import random
    slept = []
    prov = FakeProvider([TransientProviderError("a"), TransientProviderError("b"), "ok"])
    r = ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=slept.append, jitter=1.0, rng=random.Random(5))
    assert r.complete(role="x", system="s", messages=MSG, operation_id="op") == "ok"
    assert 1.0 <= slept[0] <= 2.0 and 2.0 <= slept[1] <= 3.0 and slept[0] != 1.0       # base 1 s and 2 s plus up to 1 s
    assert slept == sorted(set(slept))


def test_config_sets_a_default_jitter(conn):
    from roleplay.ai import build_router
    cfg = {"providers": {"f": {"type": "fake"}}, "default": {"provider": "f", "model": "m"}}
    assert build_router(conn, cfg, env={}).jitter == 1.0
    assert build_router(conn, {**cfg, "retry_jitter": 0}, env={}).jitter == 0.0
