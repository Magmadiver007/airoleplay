"""Model routing, retries, logging, budget and idempotency."""
from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable

from ..db import repo
from .base import (
    BudgetExceeded,
    LLMProvider,
    Message,
    ProviderError,
    TransientProviderError,
)


@dataclass(frozen=True)
class ModelRef:
    provider: str
    model: str


class ModelRouter:
    """Resolution order: personal (per character) -> role -> default."""

    def __init__(
        self,
        conn,
        providers: dict[str, LLMProvider],
        default: ModelRef,
        *,
        roles: dict[str, ModelRef] | None = None,
        personal: dict[int, ModelRef] | None = None,
        prices: dict[tuple[str, str], tuple[float, float]] | None = None,  # per 1k tokens (in, out)
        max_retries: int = 2,
        timeout: float = 60.0,
        jitter: float = 0.0,                       # random extra pause (seconds) before a retry
        rng: random.Random | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.conn = conn
        self.providers = providers
        self.default = default
        self.roles = roles or {}
        self.personal = personal or {}
        self.prices = prices or {}
        self.max_retries = max_retries
        self.timeout = timeout
        self.jitter = jitter
        self._rng = rng or random.Random()
        self._sleep = sleep

    def resolve(self, role: str, character_id: int | None = None) -> ModelRef:
        if character_id is not None and character_id in self.personal:
            return self.personal[character_id]
        return self.roles.get(role, self.default)

    # -- budget ---------------------------------------------------------
    def _check_budget(self, campaign_id: int | None, round_id: int | None, ref: ModelRef) -> None:
        if campaign_id is None:
            return
        settings = repo.get_campaign(self.conn, campaign_id)["settings"]
        max_cost = settings.get("max_cost")
        if max_cost is not None:
            if (ref.provider, ref.model) not in self.prices:
                raise BudgetExceeded(
                    f"задан max_cost, но для модели {ref.provider}/{ref.model} не настроена цена "
                    f"(prices_per_1m): расходы нельзя контролировать"
                )
            spent = self.conn.execute(
                "SELECT COALESCE(SUM(cost), 0) FROM llm_requests WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()[0]
            if spent >= max_cost:
                raise BudgetExceeded(f"campaign cost limit reached ({spent:.4f} >= {max_cost})")
        max_calls = settings.get("max_calls_per_round")
        if max_calls is not None and round_id is not None:
            calls = self.conn.execute(  # every real attempt counts, failed ones too
                "SELECT COUNT(*) FROM llm_requests WHERE round_id = ?",
                (round_id,),
            ).fetchone()[0]
            if calls >= max_calls:
                raise BudgetExceeded(f"round call limit reached ({calls} >= {max_calls})")

    def _cost(self, ref: ModelRef, tokens_in: int, tokens_out: int) -> float:
        price_in, price_out = self.prices.get((ref.provider, ref.model), (0.0, 0.0))
        return tokens_in / 1000 * price_in + tokens_out / 1000 * price_out

    def _log(self, **row) -> None:
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.conn:
            self.conn.execute(f"INSERT INTO llm_requests({cols}) VALUES ({marks})", tuple(row.values()))

    # -- main entry -----------------------------------------------------
    def complete(
        self,
        *,
        role: str,
        system: str,
        messages: list[Message],
        operation_id: str,
        campaign_id: int | None = None,
        round_id: int | None = None,
        character_id: int | None = None,
        json_mode: bool = False,
    ) -> str:
        # Idempotency: a finished operation is never sent to the model twice.
        done = self.conn.execute(
            "SELECT response FROM llm_requests WHERE operation_id = ? AND status = 'ok'",
            (operation_id,),
        ).fetchone()
        if done is not None:
            return done["response"]

        ref = self.resolve(role, character_id)
        provider = self.providers[ref.provider]
        base = dict(
            campaign_id=campaign_id, round_id=round_id, operation_id=operation_id,
            role=role, character_id=character_id, provider=ref.provider, model=ref.model,
        )

        last_error: ProviderError | None = None
        for attempt in range(self.max_retries + 1):
            self._check_budget(campaign_id, round_id, ref)   # before every real request, retries included
            started = time.perf_counter()
            try:
                resp = provider.complete(
                    model=ref.model, system=system, messages=messages, json_mode=json_mode,
                    timeout=self.timeout,
                )
            except TransientProviderError as e:
                self._log(**base, status="error", error=str(e),
                          latency_ms=int((time.perf_counter() - started) * 1000))
                last_error = e
                if attempt < self.max_retries:
                    wait = max(2 ** attempt, e.retry_after or 0) + self._rng.uniform(0, self.jitter)
                    self._sleep(min(wait, 60))
                continue
            except ProviderError as e:
                self._log(**base, status="error", error=str(e),
                          latency_ms=int((time.perf_counter() - started) * 1000))
                raise
            self._log(
                **base, status="ok", response=resp.text,
                input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                cost=self._cost(ref, resp.usage.input_tokens, resp.usage.output_tokens),
                cost_known=int((ref.provider, ref.model) in self.prices),  # 0: price not configured
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return resp.text
        assert last_error is not None
        raise last_error
