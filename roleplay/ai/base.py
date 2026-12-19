"""Provider-independent LLM interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class ProviderError(Exception):
    """A provider call failed and retrying will not help."""


class TransientProviderError(ProviderError):
    """Network error, timeout, rate limit: worth retrying."""

    def __init__(self, message: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after  # seconds the provider asked us to wait


class BudgetExceeded(Exception):
    """Campaign budget (cost or calls per round) is used up. Game should pause."""


@dataclass(frozen=True)
class Message:
    role: str      # "user" | "assistant"
    content: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Response:
    text: str
    usage: Usage = field(default_factory=Usage)


class LLMProvider(ABC):
    name: str

    @abstractmethod
    def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        json_mode: bool = False,
        timeout: float = 60.0,
    ) -> Response:
        """Return the model reply. Raise ProviderError / TransientProviderError."""
