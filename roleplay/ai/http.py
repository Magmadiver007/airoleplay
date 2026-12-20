"""Tiny HTTP helper on the standard library (no extra dependencies)."""
from __future__ import annotations

import http.client
import json
import time
from email.utils import parsedate_to_datetime
import socket
import urllib.error
import urllib.request
from urllib.parse import urlparse

from .base import ProviderError, TransientProviderError

TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}


def _parse(raw: bytes) -> dict:
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text[:500]}
    return data if isinstance(data, dict) else {"raw": text[:500]}


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that only tries IPv4 addresses (for broken IPv6 routes)."""

    def connect(self):
        last: OSError | None = None
        for _fam, _type, _proto, _name, addr in socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM):
            try:
                sock = socket.create_connection(addr[:2], self.timeout, self.source_address)
                break
            except OSError as e:
                last = e
        else:
            raise last or OSError(f"no IPv4 address for {self.host}")
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4HTTPSConnection, req)


def post_json(
    url: str, headers: dict, payload: dict, timeout: float, proxy: str | None = None,
    ipv4_only: bool = False,
) -> tuple[int, dict, dict]:
    """POST JSON. Returns (status, body, lower-cased response headers).

    HTTP error statuses are returned, not raised; the caller maps them.
    Network-level failures raise TransientProviderError.
    `proxy`: "http://127.0.0.1:8080" forces that proxy, "direct" forces no proxy,
    None uses the system/environment settings.
    """
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8", **headers},
    )
    handlers: list = []
    if proxy == "direct":          # ignore system/environment proxy settings
        handlers.append(urllib.request.ProxyHandler({}))
    elif proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    if ipv4_only:
        handlers.append(_IPv4HTTPSHandler())
    opener = urllib.request.build_opener(*handlers)  # no proxy handler given: system/env proxies
    host = urlparse(url).hostname or url
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, _parse(resp.read()), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, _parse(e.read()), {k.lower(): v for k, v in e.headers.items()}
    except OSError as e:  # URLError, timeouts, refused connections
        reason = getattr(e, "reason", e)
        if isinstance(e, TimeoutError):  # connected and sent the request, but no reply
            raise TransientProviderError(
                f"нет ответа от {host} за {timeout:g} с: соединение установлено, но сервер не отвечает "
                f"(блокировка или сильное замедление?)"
            ) from e
        if isinstance(reason, TimeoutError):  # could not even connect
            raise TransientProviderError(
                f"не удалось подключиться к {host} за {timeout:g} с (адрес недоступен из вашей сети?)"
            ) from e
        raise TransientProviderError(f"network error ({host}): {reason}") from e


def retry_after_from_headers(headers: dict) -> float | None:
    """Retry-After is either seconds or an HTTP date."""
    value = headers.get("retry-after", "").strip()
    try:
        return float(value)
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def raise_for_http(status: int, message: str, retry_after: float | None = None) -> None:
    text = f"HTTP {status}: {message}"
    if status in TRANSIENT_STATUSES:
        raise TransientProviderError(text, retry_after=retry_after)
    if status in (401, 403):
        text += " (проверьте API-ключ и права доступа)"
    raise ProviderError(text)
