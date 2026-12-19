"""Client-side request spacing, useful for free tiers with low RPM limits."""
from __future__ import annotations

import time
from typing import Callable


class RateLimiter:
    def __init__(
        self,
        requests_per_minute: float | None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.interval = 60.0 / requests_per_minute if requests_per_minute else 0.0
        self._clock, self._sleep = clock, sleep
        self._next = 0.0

    def wait(self) -> None:
        if not self.interval:
            return
        now = self._clock()
        start = max(now, self._next)
        if start > now:
            self._sleep(start - now)
        self._next = start + self.interval
