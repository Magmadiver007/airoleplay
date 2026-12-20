"""Any OpenAI-compatible chat/completions endpoint: OpenRouter, Ollama, LM Studio, vLLM, OpenAI..."""
from __future__ import annotations

from ..base import LLMProvider, Message, ProviderError, Response, TransientProviderError, Usage
from ..http import post_json, raise_for_http, retry_after_from_headers
from ..ratelimit import RateLimiter


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        name: str = "openai_compatible",
        temperature: float | None = None,
        max_tokens: int = 2048,
        max_tokens_param: str = "max_tokens",   # newer OpenAI models want "max_completion_tokens"
        requests_per_minute: float | None = None,
        proxy: str | None = None,
        ipv4_only: bool = False,
        extra_headers: dict | None = None,
        extra_body: dict | None = None,
        limiter: RateLimiter | None = None,
    ):
        self.name = name
        self._base = base_url.rstrip("/")
        self._key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._max_param = max_tokens_param
        self._headers = dict(extra_headers or {})
        self._extra_body = dict(extra_body or {})
        self._limiter = limiter or RateLimiter(requests_per_minute)
        self._proxy = proxy
        self._ipv4_only = ipv4_only

    @property
    def base_url(self) -> str:
        return self._base

    def complete(self, *, model, system, messages: list[Message], json_mode=False, timeout=60.0) -> Response:
        msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": m.role, "content": m.content} for m in messages
        ]
        body: dict = {"model": model, "messages": msgs, self._max_param: self._max_tokens, **self._extra_body}
        if self._temperature is not None:
            body["temperature"] = self._temperature
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = dict(self._headers)
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"

        self._limiter.wait()
        status, data, resp_headers = post_json(f"{self._base}/chat/completions", headers, body, timeout, self._proxy, self._ipv4_only)
        if status != 200:
            err = data.get("error")
            message = err.get("message") if isinstance(err, dict) else (err or data.get("raw", "unknown error"))
            raise_for_http(status, str(message), retry_after_from_headers(resp_headers))

        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        if not text.strip():
            if choices and choices[0].get("finish_reason") == "length":
                raise ProviderError("empty reply: finish_reason=length (raise max_tokens)")
            raise TransientProviderError("empty reply from provider")
        usage = data.get("usage") or {}
        return Response(
            text=text,
            usage=Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)),
        )
