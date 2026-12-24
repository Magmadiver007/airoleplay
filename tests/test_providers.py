import socket

import pytest

from roleplay.ai import (
    GeminiProvider, Message, OpenAICompatibleProvider, ProviderError, TransientProviderError,
)
from roleplay.ai.ratelimit import RateLimiter
from tests.conftest import gemini_reply

MSGS = [Message("user", "привет"), Message("assistant", "здравствуй"), Message("user", "как дела?")]


def gemini(stub, **kw):
    return GeminiProvider("KEY123", base_url=stub.url + "/v1beta", **kw)


# ---- Gemini -----------------------------------------------------------------
def test_gemini_request_shape(stub):
    stub.reply(200, gemini_reply('{"ok": true}'))
    resp = gemini(stub, temperature=0.7, max_output_tokens=300).complete(
        model="models/gemini-x", system="Ты мастер.", messages=MSGS, json_mode=True
    )
    req = stub.requests[0]
    assert req["path"] == "/v1beta/models/gemini-x:generateContent"
    assert req["headers"]["x-goog-api-key"] == "KEY123"
    body = req["body"]
    assert body["systemInstruction"] == {"parts": [{"text": "Ты мастер."}]}
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["contents"][0]["parts"] == [{"text": "привет"}]
    gen = body["generationConfig"]
    assert gen == {"maxOutputTokens": 300, "temperature": 0.7, "responseMimeType": "application/json"}
    assert resp.text == '{"ok": true}'


def test_gemini_counts_thinking_tokens_and_skips_thought_parts(stub):
    stub.reply(200, {
        "candidates": [{"content": {"parts": [{"text": "размышляю", "thought": True}, {"text": "ответ"}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3, "thoughtsTokenCount": 20},
    })
    resp = gemini(stub).complete(model="m", system="", messages=MSGS)
    assert resp.text == "ответ"
    assert (resp.usage.input_tokens, resp.usage.output_tokens) == (7, 23)


def test_gemini_no_system_instruction_when_empty(stub):
    stub.reply(200, gemini_reply("x"))
    gemini(stub).complete(model="m", system="", messages=MSGS)
    assert "systemInstruction" not in stub.requests[0]["body"]
    assert "responseMimeType" not in stub.requests[0]["body"]["generationConfig"]


def test_gemini_rate_limit_is_transient_with_retry_delay(stub):
    stub.reply(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED",
                               "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                            "retryDelay": "34s"}]}})
    with pytest.raises(TransientProviderError) as e:
        gemini(stub).complete(model="m", system="", messages=MSGS)
    assert e.value.retry_after == 34.0 and "quota" in str(e.value)


@pytest.mark.parametrize("status", [500, 503])
def test_gemini_server_errors_are_transient(stub, status):
    stub.reply(status, {"error": {"message": "boom"}})
    with pytest.raises(TransientProviderError):
        gemini(stub).complete(model="m", system="", messages=MSGS)


def test_gemini_bad_key_is_permanent_and_does_not_leak_key(stub):
    stub.reply(403, {"error": {"message": "API key not valid"}})
    with pytest.raises(ProviderError) as e:
        gemini(stub).complete(model="m", system="", messages=MSGS)
    assert not isinstance(e.value, TransientProviderError)
    assert "ключ" in str(e.value) and "KEY123" not in str(e.value)


def test_gemini_blocked_prompt_is_permanent(stub):
    stub.reply(200, {"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(ProviderError) as e:
        gemini(stub).complete(model="m", system="", messages=MSGS)
    assert not isinstance(e.value, TransientProviderError) and "SAFETY" in str(e.value)


def test_gemini_empty_reply_max_tokens_is_permanent(stub):
    stub.reply(200, {"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]})
    with pytest.raises(ProviderError) as e:
        gemini(stub).complete(model="m", system="", messages=MSGS)
    assert not isinstance(e.value, TransientProviderError) and "max_output_tokens" in str(e.value)


def test_gemini_empty_reply_is_retryable(stub):
    stub.reply(200, {"candidates": [{"content": {"parts": [{"text": " "}]}, "finishReason": "STOP"}]})
    with pytest.raises(TransientProviderError):
        gemini(stub).complete(model="m", system="", messages=MSGS)


def test_network_failure_is_transient():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # nobody listens on it
    prov = GeminiProvider("k", base_url=f"http://127.0.0.1:{port}/v1beta")
    with pytest.raises(TransientProviderError):
        prov.complete(model="m", system="", messages=MSGS, timeout=2)


# ---- OpenAI-compatible --------------------------------------------------------
def test_openai_compat_request_and_response(stub):
    stub.reply(200, {"choices": [{"message": {"content": "привет!"}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 12, "completion_tokens": 4}})
    prov = OpenAICompatibleProvider(stub.url + "/v1", "SECRET", max_tokens=100,
                                    extra_headers={"X-Title": "airoleplay"})
    resp = prov.complete(model="qwen", system="Ты персонаж.", messages=MSGS, json_mode=True)
    req = stub.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["authorization"] == "Bearer SECRET" and req["headers"]["x-title"] == "airoleplay"
    body = req["body"]
    assert body["model"] == "qwen" and body["max_tokens"] == 100
    assert body["messages"][0] == {"role": "system", "content": "Ты персонаж."}
    assert body["response_format"] == {"type": "json_object"}
    assert resp.text == "привет!" and resp.usage.input_tokens == 12 and resp.usage.output_tokens == 4


def test_openai_compat_without_key_sends_no_auth_header(stub):
    stub.reply(200, {"choices": [{"message": {"content": "ok"}}]})
    OpenAICompatibleProvider(stub.url).complete(model="m", system="", messages=MSGS)
    assert "authorization" not in stub.requests[0]["headers"]


def test_openai_compat_rate_limit_uses_retry_after_header(stub):
    stub.reply(429, {"error": {"message": "slow down"}}, {"Retry-After": "12"})
    with pytest.raises(TransientProviderError) as e:
        OpenAICompatibleProvider(stub.url).complete(model="m", system="", messages=MSGS)
    assert e.value.retry_after == 12.0


def test_openai_compat_auth_error_is_permanent(stub):
    stub.reply(401, {"error": {"message": "bad key"}})
    with pytest.raises(ProviderError) as e:
        OpenAICompatibleProvider(stub.url).complete(model="m", system="", messages=MSGS)
    assert not isinstance(e.value, TransientProviderError)


# ---- rate limiter -----------------------------------------------------------------
def test_rate_limiter_spaces_requests():
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    rl = RateLimiter(10, clock=lambda: now[0], sleep=sleep)  # one request per 6 s
    rl.wait()
    rl.wait()
    rl.wait()
    assert slept == [6.0, 6.0]
    now[0] += 100
    rl.wait()
    assert slept == [6.0, 6.0]  # long pause: no extra waiting


def test_rate_limiter_disabled_by_default():
    slept = []
    rl = RateLimiter(None, sleep=slept.append)
    for _ in range(5):
        rl.wait()
    assert slept == []


# ---- timeouts, proxy, diagnostics ------------------------------------------------
def test_read_timeout_gives_clear_transient_error(stub):
    stub.delay = 0.6
    stub.reply(200, gemini_reply("late"))
    with pytest.raises(TransientProviderError, match="нет ответа от 127.0.0.1"):
        gemini(stub).complete(model="m", system="", messages=MSGS, timeout=0.2)


def test_proxy_option_routes_request_through_proxy(stub):
    stub.reply(200, {"choices": [{"message": {"content": "ok"}}]})
    prov = OpenAICompatibleProvider("http://example.invalid/v1", proxy=stub.url)
    assert prov.complete(model="m", system="", messages=MSGS).text == "ok"
    assert stub.requests[0]["path"] == "http://example.invalid/v1/chat/completions"


def test_router_passes_timeout_to_provider(conn):
    from roleplay.ai import FakeProvider, ModelRef, ModelRouter
    prov = FakeProvider(["x"])
    ModelRouter(conn, {"a": prov}, ModelRef("a", "m"), timeout=7).complete(
        role="r", system="s", messages=MSGS, operation_id="o")
    assert prov.calls[0]["timeout"] == 7


def test_hints_for_common_failures():
    from roleplay.ai.diagnostics import hint_for, proxy_summary
    assert "регион" in hint_for("HTTP 400: User location is not supported for the API use.")
    assert "не ответил" in hint_for("нет ответа от x за 20 с (соединение блокируется?)")
    assert "имя модели" in hint_for("HTTP 404: model not found")
    assert hint_for("что-то другое") is None
    assert isinstance(proxy_summary(), str)


def test_check_ref_reports_failure_fast(conn, stub):
    from roleplay.ai import ModelRef, build_router
    stub.reply(400, {"error": {"message": "User location is not supported for the API use."}})
    cfg = {"providers": {"g": {"type": "gemini", "api_key_env": "K", "base_url": stub.url + "/v1beta"}},
           "default": {"provider": "g", "model": "m"}}
    from roleplay.ai.diagnostics import check_ref
    router = build_router(conn, cfg, env={"K": "x"}, max_retries=0)
    ok, text, _ = check_ref(router, ModelRef("g", "m"), timeout=5)
    assert not ok and "location is not supported" in text


def test_proxy_direct_ignores_environment_proxy(stub, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # dead proxy
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    stub.reply(200, {"choices": [{"message": {"content": "ok"}}]})
    direct = OpenAICompatibleProvider(stub.url, proxy="direct")
    assert direct.complete(model="m", system="", messages=MSGS, timeout=5).text == "ok"
    assert stub.requests[0]["path"] == "/chat/completions"  # reached the server itself, not the proxy


def test_connect_timeout_message_differs_from_read_timeout(monkeypatch):
    import urllib.error
    import urllib.request

    def fake_open(self, *a, **kw):  # what urllib raises when the TCP connect itself times out
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    prov = GeminiProvider("k", base_url="https://example.invalid/v1beta")
    with pytest.raises(TransientProviderError) as e:
        prov.complete(model="m", system="", messages=MSGS, timeout=5)
    assert "не удалось подключиться к example.invalid" in str(e.value)


def test_ipv4_only_flag_works_against_local_server(stub):
    stub.reply(200, gemini_reply("ok"))
    prov = GeminiProvider("k", base_url=stub.url + "/v1beta", ipv4_only=True)
    assert prov.complete(model="m", system="", messages=MSGS).text == "ok"


def test_retry_after_accepts_http_date(stub):
    import email.utils
    import time
    stub.reply(429, {"error": {"message": "slow"}}, {"Retry-After": email.utils.formatdate(time.time() + 30, usegmt=True)})
    with pytest.raises(TransientProviderError) as e:
        OpenAICompatibleProvider(stub.url).complete(model="m", system="", messages=MSGS)
    assert 20 < e.value.retry_after <= 31


def test_openai_compat_max_tokens_parameter_name_is_configurable(stub):
    stub.reply(200, {"choices": [{"message": {"content": "ok"}}]})
    prov = OpenAICompatibleProvider(stub.url, max_tokens=50, max_tokens_param="max_completion_tokens")
    prov.complete(model="m", system="", messages=MSGS)
    body = stub.requests[0]["body"]
    assert body["max_completion_tokens"] == 50 and "max_tokens" not in body


def test_environment_proxy_is_used_by_default(stub, monkeypatch):
    """Containers get the proxy from HTTP_PROXY/HTTPS_PROXY in .env: no provider option needed."""
    monkeypatch.setenv("HTTP_PROXY", stub.url)
    monkeypatch.setenv("http_proxy", stub.url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    stub.reply(200, {"choices": [{"message": {"content": "ok"}}]})
    prov = OpenAICompatibleProvider("http://example.invalid/v1")
    assert prov.complete(model="m", system="", messages=MSGS).text == "ok"
    assert stub.requests[0]["path"] == "http://example.invalid/v1/chat/completions"
