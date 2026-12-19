"""Check that every model in the config answers.

    python -m roleplay.smoke --config roleplay.config.json
"""
from __future__ import annotations

import argparse
import time

from .ai import ConfigError, Message, ProviderError, build_router, load_config
from .db import connect


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="roleplay.config.json")
    args = ap.parse_args()

    conn = connect(":memory:")
    try:
        cfg = load_config(args.config)
        cfg.pop("personal", None)  # needs a campaign; roles and default are enough here
        router = build_router(conn, cfg)
    except (OSError, ConfigError) as e:
        print(f"Ошибка конфигурации: {e}")
        return 2

    refs = {router.default, *router.roles.values()}
    failed = 0
    for ref in sorted(refs, key=lambda r: (r.provider, r.model)):
        started = time.perf_counter()
        try:
            text = router.complete(
                role="smoke", system="Отвечай коротко.",
                messages=[Message("user", "Скажи одно слово по-русски: привет")],
                operation_id=f"smoke:{ref.provider}:{ref.model}:{time.time()}",
            ) if router.resolve("smoke") == ref else _direct(router, ref)
            print(f"OK   {ref.provider}/{ref.model}: {text.strip()[:60]!r} ({time.perf_counter() - started:.1f} c)")
        except ProviderError as e:
            failed += 1
            print(f"FAIL {ref.provider}/{ref.model}: {e}")
    return 1 if failed else 0


def _direct(router, ref):
    prov = router.providers[ref.provider]
    return prov.complete(
        model=ref.model, system="Отвечай коротко.",
        messages=[Message("user", "Скажи одно слово по-русски: привет")],
    ).text


if __name__ == "__main__":
    raise SystemExit(main())
