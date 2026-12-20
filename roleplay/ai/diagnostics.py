"""Helpers for smoke tests and pre-flight checks: fail fast, explain why."""
from __future__ import annotations

import re
import time
import urllib.request

from .base import Message, ProviderError
from .router import ModelRef, ModelRouter

REGION_HINT = (
    "Google отклонил запрос по региону (по IP-адресу). Gemini API доступен не во всех странах, "
    "список: ai.google.dev/gemini-api/docs/available-regions. Варианты: другой провайдер "
    "(OpenRouter, локальная модель через Ollama) или сеть из поддерживаемого региона; "
    "учтите, что обход региональных ограничений может противоречить условиям Google."
)
NETWORK_HINT = (
    "Сервер не ответил. Частые причины: доступ к API блокируется или замедляется сетью или регионом; "
    'сломанный IPv6 (в конфиге провайдера попробуйте "ipv4_only": true); системный прокси, который '
    'использует Python, но не curl ("proxy": "direct" или адрес своего прокси). '
    "Подробная проверка по шагам: python -m roleplay.netcheck"
)
MODEL_HINT = "Проверьте имя модели в конфиге (список доступных моделей есть в Google AI Studio)."
QUOTA_HINT = "Упёрлись в лимит запросов или квоты. Уменьшите requests_per_minute или подождите."


def hint_for(error: str) -> str | None:
    e = error.lower()
    if "location is not supported" in e:
        return REGION_HINT
    if "нет ответа" in e or "не удалось подключиться" in e or "network error" in e:
        return NETWORK_HINT
    if "http 404" in e:
        return MODEL_HINT
    if "http 429" in e:
        return QUOTA_HINT
    return None


def _mask(url: str) -> str:
    return re.sub(r"//[^/@]*@", "//***@", url)


def proxy_summary() -> str:
    """Proxies that Python will use for requests (system settings / environment)."""
    proxies = urllib.request.getproxies()
    return ", ".join(f"{k}={_mask(v)}" for k, v in proxies.items()) or "нет"


def check_ref(router: ModelRouter, ref: ModelRef, timeout: float) -> tuple[bool, str, float]:
    """Send one tiny request straight to the provider. Returns (ok, text_or_error, seconds)."""
    started = time.perf_counter()
    try:
        resp = router.providers[ref.provider].complete(
            model=ref.model, system="Отвечай коротко.",
            messages=[Message("user", "Скажи одно слово по-русски: привет")], timeout=timeout,
        )
        return True, resp.text.strip(), time.perf_counter() - started
    except ProviderError as e:
        return False, str(e), time.perf_counter() - started
