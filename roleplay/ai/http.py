"""Tiny HTTP helper on the standard library (no extra dependencies)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .base import ProviderError, TransientProviderError

TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


def _parse(raw: bytes) -> dict:
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text[:500]}
    return data if isinstance(data, dict) else {"raw": text[:500]}


def post_json(url: str, headers: dict, payload: dict, timeout: float) -> tuple[int, dict, dict]:
    """POST JSON. Returns (status, body, lower-cased response headers).

    HTTP error statuses are returned, not raised; the caller maps them.
    Network-level failures raise TransientProviderError.
    """
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, _parse(resp.read()), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, _parse(e.read()), {k.lower(): v for k, v in e.headers.items()}
    except OSError as e:  # URLError, timeouts, refused connections
        raise TransientProviderError(f"network error: {e}") from e


def retry_after_from_headers(headers: dict) -> float | None:
    try:
        return float(headers.get("retry-after", ""))
    except ValueError:
        return None


def raise_for_http(status: int, message: str, retry_after: float | None = None) -> None:
    text = f"HTTP {status}: {message}"
    if status in TRANSIENT_STATUSES:
        raise TransientProviderError(text, retry_after=retry_after)
    if status in (401, 403):
        text += " (проверьте API-ключ и права доступа)"
    raise ProviderError(text)
