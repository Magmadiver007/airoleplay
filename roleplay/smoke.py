"""Check that every model in the config answers (fast, no retries).

    python -m roleplay.smoke --config roleplay.config.json
"""
from __future__ import annotations

import argparse

from .ai import ConfigError, ModelRef, build_router, load_config
from .ai.diagnostics import check_ref, hint_for, proxy_summary
from .db import connect


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for each model")
    ap.add_argument("--model", help="check this model of the default provider instead of the configured one")
    args = ap.parse_args()

    conn = connect(":memory:")
    try:
        cfg = load_config(args.config)
        cfg.pop("personal", None)  # needs a campaign; default and roles are enough here
        router = build_router(conn, cfg, max_retries=0)
    except (OSError, ConfigError) as e:
        print(f"Ошибка конфигурации: {e}")
        return 2

    if args.model:
        router.default = ModelRef(router.default.provider, args.model)
    print(f"Прокси, которые видит Python: {proxy_summary()}")
    refs = sorted({router.default, *router.roles.values()}, key=lambda r: (r.provider, r.model))
    failed = 0
    try:
        for ref in refs:
            ok, text, secs = check_ref(router, ref, args.timeout)
            if ok:
                print(f"OK   {ref.provider}/{ref.model}: {text[:60]!r} ({secs:.1f} с)")
            else:
                failed += 1
                print(f"FAIL {ref.provider}/{ref.model} ({secs:.1f} с): {text}")
                hint = hint_for(text)
                if hint:
                    print(f"     Подсказка: {hint}")
    except KeyboardInterrupt:
        print("\nПрервано.")
        return 130
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
