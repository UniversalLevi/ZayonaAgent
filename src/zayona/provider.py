"""Model provider abstraction. The chat engine depends on this, never on Ollama directly."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol


class ProviderError(Exception):
    """Generic provider failure."""


class ProviderUnavailable(ProviderError):
    """The model runtime cannot be reached."""


class ProviderTimeout(ProviderError):
    """The model runtime did not respond in time."""


class ModelNotFoundError(ProviderError):
    """The requested model is not installed."""


@dataclass
class ModelInfo:
    name: str
    size_bytes: int = 0


@dataclass
class GenerationOptions:
    num_ctx: int
    temperature: float
    max_tokens: int
    think: bool
    keep_alive: str


@dataclass
class ChatChunk:
    content: str = ""
    thinking: str = ""
    done: bool = False
    stats: dict = field(default_factory=dict)
    tool_calls: list[dict] = field(default_factory=list)  # [{'name': str, 'arguments': dict}]


class ModelProvider(Protocol):
    async def list_models(self, *, quick: bool = False) -> list[ModelInfo]: ...

    def stream_chat(
        self, model: str, messages: list[dict], options: GenerationOptions, tools: list[dict] | None = None
    ) -> AsyncIterator[ChatChunk]: ...

    async def load(self, model: str, keep_alive: str) -> None: ...

    async def unload(self, model: str) -> None: ...

    async def aclose(self) -> None: ...
