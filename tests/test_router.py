import pytest

from roleplay.ai import (
    BudgetExceeded, FakeProvider, Message, ModelRef, ModelRouter,
    ProviderError, TransientProviderError,
)
from roleplay.db import repo
from tests.conftest import make_campaign

MSG = [Message("user", "hi")]


def router(conn, providers, **kw):
    return ModelRouter(conn, providers, ModelRef("a", "m-default"), sleep=lambda s: None, **kw)


def test_resolution_order_personal_role_default(conn):
    r = router(conn, {"a": FakeProvider(["x"])},
               roles={"gm": ModelRef("a", "m-gm")}, personal={7: ModelRef("a", "m-personal")})
    assert r.resolve("character").model == "m-default"
    assert r.resolve("gm").model == "m-gm"
    assert r.resolve("gm", character_id=7).model == "m-personal"


def test_call_is_logged_with_tokens_and_cost(conn):
    prov = FakeProvider(["ответ"], name="a")
    r = router(conn, {"a": prov}, prices={("a", "m-default"): (1.0, 2.0)})
    assert r.complete(role="character", system="s" * 40, messages=MSG, operation_id="op1") == "ответ"
    row = conn.execute("SELECT * FROM llm_requests").fetchone()
    assert row["status"] == "ok" and row["provider"] == "a" and row["cost"] > 0


def test_same_operation_is_not_sent_twice(conn):
    prov = FakeProvider(["one", "two"])
    r = router(conn, {"a": prov})
    first = r.complete(role="x", system="s", messages=MSG, operation_id="op")
    second = r.complete(role="x", system="s", messages=MSG, operation_id="op")
    assert first == second == "one" and len(prov.calls) == 1


def test_transient_errors_are_retried(conn):
    prov = FakeProvider([TransientProviderError("429"), TransientProviderError("timeout"), "ok"])
    r = router(conn, {"a": prov})
    assert r.complete(role="x", system="s", messages=MSG, operation_id="op") == "ok"
    statuses = [x["status"] for x in conn.execute("SELECT status FROM llm_requests ORDER BY id")]
    assert statuses == ["error", "error", "ok"]


def test_retries_give_up(conn):
    prov = FakeProvider([TransientProviderError("a")] * 3)
    r = router(conn, {"a": prov}, max_retries=2)
    with pytest.raises(TransientProviderError):
        r.complete(role="x", system="s", messages=MSG, operation_id="op")


def test_permanent_error_is_not_retried(conn):
    prov = FakeProvider([ProviderError("bad key"), "never"])
    r = router(conn, {"a": prov})
    with pytest.raises(ProviderError):
        r.complete(role="x", system="s", messages=MSG, operation_id="op")
    assert len(prov.calls) == 1


def test_cost_budget_stops_calls(conn):
    cid, _ = make_campaign(conn, max_cost=0.001)
    prov = FakeProvider.cycle(["x" * 400])
    r = router(conn, {"a": prov}, prices={("a", "m-default"): (10.0, 10.0)})
    r.complete(role="x", system="s", messages=MSG, operation_id="1", campaign_id=cid)
    with pytest.raises(BudgetExceeded):
        r.complete(role="x", system="s", messages=MSG, operation_id="2", campaign_id=cid)


def test_calls_per_round_budget(conn):
    cid, _ = make_campaign(conn, max_calls_per_round=2)
    with conn:
        conn.execute("INSERT INTO rounds(id, campaign_id, number) VALUES (1, ?, 1)", (cid,))
    r = router(conn, {"a": FakeProvider.cycle(["x"])})
    for i in range(2):
        r.complete(role="x", system="s", messages=MSG, operation_id=str(i), campaign_id=cid, round_id=1)
    with pytest.raises(BudgetExceeded):
        r.complete(role="x", system="s", messages=MSG, operation_id="3", campaign_id=cid, round_id=1)


def test_failed_attempts_count_against_the_round_budget(conn):
    cid, _ = make_campaign(conn, max_calls_per_round=2)
    with conn:
        conn.execute("INSERT INTO rounds(id, campaign_id, number) VALUES (1, ?, 1)", (cid,))
    prov = FakeProvider([TransientProviderError("sбой"), "ok", "never"])
    r = router(conn, {"a": prov})
    r.complete(role="x", system="s", messages=MSG, operation_id="1", campaign_id=cid, round_id=1)  # error + ok = 2 calls
    with pytest.raises(BudgetExceeded):
        r.complete(role="x", system="s", messages=MSG, operation_id="2", campaign_id=cid, round_id=1)
    assert len(prov.calls) == 2


def test_unknown_price_is_flagged_not_treated_as_free(conn):
    prov = FakeProvider.cycle(["x"], name="a")
    r = router(conn, {"a": prov}, prices={("a", "priced"): (1.0, 1.0)})
    r.complete(role="x", system="s", messages=MSG, operation_id="1")                      # default model: no price
    r.roles["cheap"] = ModelRef("a", "priced")
    r.complete(role="cheap", system="s", messages=MSG, operation_id="2")
    rows = [(x["model"], x["cost_known"]) for x in conn.execute("SELECT model, cost_known FROM llm_requests ORDER BY id")]
    assert rows == [("m-default", 0), ("priced", 1)]
