"""Google Gemini (Developer API, generateContent)."""
from __future__ import annotations

from ..base import LLMProvider, Message, ProviderError, Response, TransientProviderError, Usage
from ..http import post_json, raise_for_http
from ..ratelimit import RateLimiter

_BLOCKED_FINISH = {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY"}


def _retry_delay(error: dict) -> float | None:
    """Gemini puts the wait time into error.details[].retryDelay, e.g. "34s"."""
    for item in error.get("details", []) or []:
        delay = item.get("retryDelay") if isinstance(item, dict) else None
        if delay:
            try:
                return float(str(delay).rstrip("s"))
            except ValueError:
                return None
    return None


class GeminiProvider(LLMProvider):
    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(
        self,
        api_key: str,
        *,
        name: str = "gemini",
        base_url: str = DEFAULT_BASE_URL,
        temperature: float | None = None,
        max_output_tokens: int = 2048,   # thinking models spend part of this on thinking
        requests_per_minute: float | None = None,
        proxy: str | None = None,
        ipv4_only: bool = False,
        extra_generation_config: dict | None = None,
        limiter: RateLimiter | None = None,
    ):
        self.name = name
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._temperature = temperature
        self._max_tokens = max_output_tokens
        self._extra = extra_generation_config or {}
        self._limiter = limiter or RateLimiter(requests_per_minute)
        self._proxy = proxy
        self._ipv4_only = ipv4_only

    @property
    def base_url(self) -> str:
        return self._base

    def complete(self, *, model, system, messages: list[Message], json_mode=False, timeout=60.0) -> Response:
        gen: dict = {"maxOutputTokens": self._max_tokens, **self._extra}
        if self._temperature is not None:
            gen["temperature"] = self._temperature
        if json_mode:
            gen["responseMimeType"] = "application/json"
        body: dict = {
            "contents": [
                {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
                for m in messages
            ],
            "generationConfig": gen,
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        model_id = model.removeprefix("models/")
        self._limiter.wait()
        status, data, headers = post_json(
            f"{self._base}/models/{model_id}:generateContent",
            {"x-goog-api-key": self._key},
            body,
            timeout,
            self._proxy,
            self._ipv4_only,
        )
        if status != 200:
            err = data.get("error", {}) if isinstance(data.get("error"), dict) else {}
            raise_for_http(status, err.get("message") or data.get("raw", "unknown error"), _retry_delay(err))
        return self._parse(data)

    @staticmethod
    def _parse(data: dict) -> Response:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise ProviderError(f"prompt blocked by Gemini: {block}")
        candidates = data.get("candidates") or []
        if not candidates:
            raise TransientProviderError("Gemini returned no candidates")
        cand = candidates[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        finish = cand.get("finishReason")
        if not text.strip():
            if finish in _BLOCKED_FINISH:
                raise ProviderError(f"reply blocked by Gemini: {finish}")
            if finish == "MAX_TOKENS":
                raise ProviderError(
                    "empty reply: MAX_TOKENS (raise max_output_tokens; thinking models spend tokens on thinking)"
                )
            raise TransientProviderError(f"empty reply from Gemini (finishReason={finish})")
        meta = data.get("usageMetadata") or {}
        return Response(
            text=text,
            usage=Usage(
                input_tokens=meta.get("promptTokenCount", 0),
                output_tokens=meta.get("candidatesTokenCount", 0) + meta.get("thoughtsTokenCount", 0),
            ),
        )
