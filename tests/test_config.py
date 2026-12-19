import pytest

from roleplay.ai import (
    ConfigError, FakeProvider, GeminiProvider, Message, ModelRef, OpenAICompatibleProvider,
    TransientProviderError, build_router, register_provider_type,
)
from roleplay.ai.router import ModelRouter
from roleplay.db import repo
from roleplay.engine import ModelDecider, RoundEngine
from tests.conftest import act, gemini_reply, make_campaign

ENV = {"GEMINI_API_KEY": "g-key", "OR_KEY": "or-key"}

CONFIG = {
    "providers": {
        "gemini": {"type": "gemini", "api_key_env": "GEMINI_API_KEY", "requests_per_minute": 8},
        "local": {"type": "openai_compatible", "base_url": "http://localhost:11434/v1"},
        "router": {"type": "openai_compatible", "base_url": "https://x/v1", "api_key_env": "OR_KEY"},
    },
    "default": {"provider": "gemini", "model": "gm-1"},
    "roles": {"memory": {"provider": "local", "model": "qwen"}},
    "personal": {"борис": {"provider": "router", "model": "some/model"}},
    "prices_per_1m": {"gemini/gm-1": [1.0, 4.0]},
}


def test_build_router_from_config(conn):
    cid, (ana, boris) = make_campaign(conn)
    r = build_router(conn, CONFIG, campaign_id=cid, env=ENV)
    assert isinstance(r.providers["gemini"], GeminiProvider)
    assert isinstance(r.providers["local"], OpenAICompatibleProvider)
    assert r.resolve("character") == ModelRef("gemini", "gm-1")
    assert r.resolve("memory") == ModelRef("local", "qwen")
    assert r.resolve("character", boris) == ModelRef("router", "some/model")  # name matched case-insensitively
    assert r.prices[("gemini", "gm-1")] == (0.001, 0.004)  # per 1M converted to per 1k


def test_missing_api_key_gives_clear_error(conn):
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        build_router(conn, CONFIG, campaign_id=None, env={}, )


def test_unknown_provider_reference(conn):
    cfg = {**CONFIG, "default": {"provider": "nope", "model": "x"}}
    with pytest.raises(ConfigError, match="unknown provider 'nope'"):
        build_router(conn, {**cfg, "personal": {}}, env=ENV)


def test_unknown_provider_type(conn):
    cfg = {"providers": {"x": {"type": "magic"}}, "default": {"provider": "x", "model": "m"}}
    with pytest.raises(ConfigError, match="unknown type"):
        build_router(conn, cfg, env=ENV)


def test_personal_needs_existing_character(conn):
    cid, _ = make_campaign(conn)
    cfg = {**CONFIG, "personal": {"Несуществующий": {"provider": "gemini", "model": "m"}}}
    with pytest.raises(ConfigError, match="Несуществующий"):
        build_router(conn, cfg, campaign_id=cid, env=ENV)


def test_bad_option_is_reported_as_config_error(conn):
    cfg = {"providers": {"g": {"type": "gemini", "api_key_env": "GEMINI_API_KEY", "bogus": 1}},
           "default": {"provider": "g", "model": "m"}}
    with pytest.raises(ConfigError, match="bad options"):
        build_router(conn, cfg, env=ENV)


def test_new_provider_type_plugs_in_without_touching_the_engine(conn):
    register_provider_type("always_end", lambda name, opts, key: FakeProvider.cycle([act("end_turn")], name=name))
    cfg = {"providers": {"x": {"type": "always_end"}}, "default": {"provider": "x", "model": "m"}}
    r = build_router(conn, cfg, env={})
    cid, (a, b) = make_campaign(conn)
    dec = ModelDecider(r)
    _, status = RoundEngine(conn, {a: dec, b: dec}).play_round(cid)
    assert status == "done"


def test_retry_after_from_provider_is_used_for_sleep(conn):
    slept = []
    prov = FakeProvider([TransientProviderError("429", retry_after=34.0), "ok"])
    r = ModelRouter(conn, {"p": prov}, ModelRef("p", "m"), sleep=slept.append)
    assert r.complete(role="x", system="s", messages=[Message("user", "hi")], operation_id="op") == "ok"
    assert slept == [34.0]


# ---- end to end: engine -> router -> real GeminiProvider -> local HTTP stub ----------
def test_full_round_over_real_http_with_gemini_provider(conn, stub):
    stub.reply(200, gemini_reply(act("examine", "дверь", "Я осматриваю дверь.")))
    stub.reply(200, gemini_reply(act("end_turn")))
    cfg = {
        "providers": {"gemini": {"type": "gemini", "api_key_env": "GEMINI_API_KEY",
                                 "base_url": stub.url + "/v1beta"}},
        "default": {"provider": "gemini", "model": "gemini-test"},
    }
    cid, (a, b) = make_campaign(conn, ap_per_round=2)
    router = build_router(conn, cfg, campaign_id=cid, env=ENV)
    dec = ModelDecider(router)
    _, status = RoundEngine(conn, {a: dec, b: dec}).play_round(cid)
    assert status == "done"
    assert any(p["body"] == "Я осматриваю дверь." for p in repo.feed(conn, cid))
    sent = stub.requests[0]
    assert sent["headers"]["x-goog-api-key"] == "g-key"
    assert sent["body"]["generationConfig"]["responseMimeType"] == "application/json"
    row = conn.execute("SELECT provider, model, input_tokens FROM llm_requests").fetchone()
    assert (row["provider"], row["model"], row["input_tokens"]) == ("gemini", "gemini-test", 10)
