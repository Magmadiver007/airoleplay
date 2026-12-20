"""Deterministic provider for tests and demos. Never touches the network."""
from __future__ import annotations

import itertools
from typing import Callable

from .base import LLMProvider, Message, ProviderError, Response, Usage

ScriptItem = str | Exception


class FakeProvider(LLMProvider):
    """`script` is a list consumed in order (str = reply, Exception = raised),
    or a callable `(model, system, messages) -> str`."""

    def __init__(self, script: list[ScriptItem] | Callable[..., str] | None = None, name: str = "fake"):
        self.name = name
        self._script = script
        self._queue = list(script) if isinstance(script, list) else None
        self.calls: list[dict] = []

    @classmethod
    def cycle(cls, replies: list[str], name: str = "fake") -> "FakeProvider":
        it = itertools.cycle(replies)
        return cls(lambda **_: next(it), name=name)

    def complete(self, *, model, system, messages: list[Message], json_mode=False, timeout=60.0) -> Response:
        self.calls.append({"model": model, "system": system, "messages": messages, "timeout": timeout})
        if self._queue is not None:
            if not self._queue:
                raise ProviderError("FakeProvider script exhausted")
            item = self._queue.pop(0)
        elif callable(self._script):
            item = self._script(model=model, system=system, messages=messages)
        else:
            raise ProviderError("FakeProvider has no script")
        if isinstance(item, Exception):
            raise item
        return Response(text=item, usage=Usage(input_tokens=max(1, len(system) // 4), output_tokens=max(1, len(item) // 4)))
