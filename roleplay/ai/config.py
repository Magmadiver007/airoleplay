"""Build providers and the router from a JSON config. New provider types plug in
through `register_provider_type`, the engine never needs to change."""
from __future__ import annotations

import json
import os
import time
from typing import Callable, Mapping

from ..db import repo
from .base import LLMProvider
from .fake import FakeProvider
from .providers import GeminiProvider, OpenAICompatibleProvider
from .router import ModelRef, ModelRouter


class ConfigError(ValueError):
    pass


# builder(name, options, api_key) -> provider
Builder = Callable[[str, dict, str | None], LLMProvider]
PROVIDER_TYPES: dict[str, Builder] = {}


def register_provider_type(type_name: str, builder: Builder) -> None:
    PROVIDER_TYPES[type_name] = builder


def _gemini(name, opts, key):
    if not key:
        raise ConfigError(f"provider '{name}' (gemini) needs api_key_env")
    return GeminiProvider(key, name=name, **opts)


def _openai_compatible(name, opts, key):
    if "base_url" not in opts:
        raise ConfigError(f"provider '{name}' (openai_compatible) needs base_url")
    return OpenAICompatibleProvider(api_key=key, name=name, **opts)


def _fake(name, opts, key):
    return FakeProvider.cycle(opts.get("replies") or ['{"action_type": "end_turn"}'], name=name)


register_provider_type("gemini", _gemini)
register_provider_type("openai_compatible", _openai_compatible)
register_provider_type("fake", _fake)


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_provider(name: str, cfg: dict, env: Mapping[str, str]) -> LLMProvider:
    opts = dict(cfg)
    type_name = opts.pop("type", None)
    if type_name not in PROVIDER_TYPES:
        raise ConfigError(f"provider '{name}': unknown type {type_name!r}, known: {sorted(PROVIDER_TYPES)}")
    key_env = opts.pop("api_key_env", None)
    key = None
    if key_env:
        key = env.get(key_env)
        if not key:
            raise ConfigError(
                f"provider '{name}': environment variable {key_env} is not set "
                f"(keys are never stored in the config file)"
            )
    try:
        return PROVIDER_TYPES[type_name](name, opts, key)
    except TypeError as e:
        raise ConfigError(f"provider '{name}': bad options ({e})") from e


def _ref(raw: dict, providers: dict, where: str) -> ModelRef:
    if not isinstance(raw, dict) or "provider" not in raw or "model" not in raw:
        raise ConfigError(f"{where}: expected {{'provider': ..., 'model': ...}}")
    if raw["provider"] not in providers:
        raise ConfigError(f"{where}: unknown provider '{raw['provider']}', configured: {sorted(providers)}")
    return ModelRef(raw["provider"], raw["model"])


def build_router(
    conn,
    config: dict,
    *,
    campaign_id: int | None = None,
    env: Mapping[str, str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    **router_kwargs,
) -> ModelRouter:
    env = os.environ if env is None else env
    if not config.get("providers"):
        raise ConfigError("config has no 'providers'")
    providers = {n: build_provider(n, c, env) for n, c in config["providers"].items()}
    if "default" not in config:
        raise ConfigError("config has no 'default' model")
    default = _ref(config["default"], providers, "default")
    roles = {r: _ref(v, providers, f"roles.{r}") for r, v in (config.get("roles") or {}).items()}

    personal: dict[int, ModelRef] = {}
    if config.get("personal"):
        if campaign_id is None:
            raise ConfigError("'personal' models need a campaign_id to map character names")
        by_name = {c["name"].casefold(): c["id"] for c in repo.list_characters(conn, campaign_id, False)}
        for char_name, raw in config["personal"].items():
            if char_name.casefold() not in by_name:
                raise ConfigError(f"personal: no character named '{char_name}' in this campaign")
            personal[by_name[char_name.casefold()]] = _ref(raw, providers, f"personal.{char_name}")

    prices = {}
    for key, (p_in, p_out) in (config.get("prices_per_1m") or {}).items():
        provider, _, model = key.partition("/")
        prices[(provider, model)] = (p_in / 1000, p_out / 1000)  # router wants per 1k tokens

    router_kwargs.setdefault("timeout", float(config.get("timeout_seconds", 60)))
    router_kwargs.setdefault("jitter", float(config.get("retry_jitter", 1.0)))   # spreads retries out
    if "max_retries" in config:
        router_kwargs.setdefault("max_retries", int(config["max_retries"]))
    return ModelRouter(conn, providers, default, roles=roles, personal=personal,
                       prices=prices, sleep=sleep, **router_kwargs)
