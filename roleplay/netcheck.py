"""Step-by-step network check of the Gemini host: DNS, TCP, TLS, GET, POST.

    python -m roleplay.netcheck --config roleplay.config.json

The API key is read from the environment and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import sys
import time
from urllib.parse import urlparse

from .ai import ConfigError, load_config


def _raw_http(sock, host: str, method: str, path: str, headers: dict, body: dict | None,
              read_timeout: float) -> tuple[str, str]:
    """Send one request. Returns (status line, error message from the body, if any)."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", "Connection: close",
             *[f"{k}: {v}" for k, v in headers.items()]]
    if body is not None:
        lines += ["Content-Type: application/json; charset=utf-8", f"Content-Length: {len(data)}"]
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
    sock.settimeout(read_timeout)
    buf = b""
    while b"\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    status = buf.split(b"\r\n", 1)[0].decode("latin-1")
    try:  # read the rest of a small error body (server closes the connection)
        while len(buf) < 20000:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError:
        pass
    m = re.search(rb'"message":\s*"((?:[^"\\]|\\.)*)"', buf)
    return status, (m.group(1).decode("utf-8", "replace")[:160] if m else "")


def run_test(host, ip, port, use_tls, name, method, path, headers, body, connect_timeout, read_timeout):
    """One connection, one request. Returns [(stage, ok, seconds, detail), ...]."""
    out = []
    t = time.perf_counter()
    try:
        sock = socket.create_connection((ip, port), timeout=connect_timeout)
    except OSError as e:
        return [("TCP", False, time.perf_counter() - t, str(e))]
    out.append(("TCP", True, time.perf_counter() - t, ""))
    try:
        if use_tls:
            t = time.perf_counter()
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            out.append(("TLS", True, time.perf_counter() - t, ""))
        t = time.perf_counter()
        status, message = _raw_http(sock, host, method, path, headers, body, read_timeout)
        ok = status.split(" ", 2)[1:2] == ["200"]
        detail = (status or "пустой ответ") + (f" | {message}" if message and not ok else "")
        out.append((name, ok, time.perf_counter() - t, detail))
    except TimeoutError:
        out.append((name, False, time.perf_counter() - t, f"НЕТ ОТВЕТА за {read_timeout:g} с"))
    except (OSError, ssl.SSLError) as e:
        out.append((name if use_tls and len(out) > 1 else "TLS", False, time.perf_counter() - t, str(e)))
    finally:
        sock.close()
    return out


def _list_models(base: str, key: str) -> int:
    import urllib.request
    req = urllib.request.Request(f"{base.rstrip('/')}/models?pageSize=200", headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            models = json.loads(resp.read().decode("utf-8")).get("models", [])
    except OSError as e:
        print(f"Не удалось получить список моделей: {e}")
        return 1
    names = sorted(m["name"].removeprefix("models/") for m in models
                   if "generateContent" in m.get("supportedGenerationMethods", []))
    print("Модели с generateContent:")
    for n in names:
        print(" ", n)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    ap.add_argument("--read-timeout", type=float, default=15.0)
    ap.add_argument("--connect-timeout", type=float, default=6.0)
    ap.add_argument("--model", help="check this model instead of the default one from the config")
    ap.add_argument("--list-models", action="store_true", help="print models that support generateContent")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
        name, prov = next((n, c) for n, c in cfg["providers"].items() if c.get("type") == "gemini")
        model = (args.model or cfg["default"]["model"]).removeprefix("models/")
    except (OSError, ConfigError, StopIteration, KeyError):
        print("Не удалось прочитать провайдер gemini и модель по умолчанию из конфига.")
        return 2
    key = os.environ.get(prov.get("api_key_env", ""), "")
    if not key:
        print(f"Переменная окружения {prov.get('api_key_env')} не задана.")
        return 2

    base = prov.get("base_url", "https://generativelanguage.googleapis.com/v1beta")
    if args.list_models:
        return _list_models(base, key)
    u = urlparse(base)
    host, port, use_tls = u.hostname, u.port or (443 if u.scheme == "https" else 80), u.scheme == "https"
    prefix = u.path.rstrip("/")
    hdr = {"x-goog-api-key": key}
    tests = [
        ("GET  список моделей", "GET", f"{prefix}/models?pageSize=1", None),
        ("POST короткий", "POST", f"{prefix}/models/{model}:generateContent",
         {"contents": [{"parts": [{"text": "Скажи привет"}]}], "generationConfig": {"maxOutputTokens": 64}}),
        ("POST 3 КБ", "POST", f"{prefix}/models/{model}:generateContent",
         {"contents": [{"parts": [{"text": "Повтори слово: " + "ква " * 700}]}],
          "generationConfig": {"maxOutputTokens": 64}}),
    ]

    print(f"Python {sys.version.split()[0]}, {ssl.OPENSSL_VERSION}; модель: {model}")
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except OSError as e:
        print(f"DNS: ошибка разрешения {host}: {e}")
        return 1
    v4 = list(dict.fromkeys(i[4][0] for i in infos if i[0] == socket.AF_INET))
    v6 = list(dict.fromkeys(i[4][0] for i in infos if i[0] == socket.AF_INET6))
    print(f"DNS {host}: IPv4 {len(v4)} адр., IPv6 {len(v6)} адр.")

    summary: dict[str, list[bool]] = {}
    for label, addrs in (("IPv4", v4[:2]), ("IPv6", v6[:1])):
        for ip in addrs:
            print(f"\n[{label} {ip}]")
            for tname, method, path, body in tests:
                for stage, ok, secs, detail in run_test(
                    host, ip, port, use_tls, tname, method, path, hdr, body, args.connect_timeout, args.read_timeout
                ):
                    if stage in ("TCP", "TLS") and ok:
                        continue  # only print failures of the lower stages
                    mark = "ok  " if ok else "FAIL"
                    print(f"  {mark} {stage:<22} {secs:5.1f} с  {detail}")
                    if stage not in ("TCP", "TLS") or not ok:
                        summary.setdefault(label, []).append(ok)
    print("\nИтог:")
    for label in ("IPv4", "IPv6"):
        if label in summary:
            print(f"  {label}: {'все запросы прошли' if all(summary[label]) else 'есть сбои (см. выше)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
