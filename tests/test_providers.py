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
