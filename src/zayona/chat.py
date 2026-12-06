"""Chat service: model resolution, context building, streaming, cancellation, timeouts, persistence."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .context import ContextTooLargeError, build_context
from .provider import (
    ChatChunk,
    GenerationOptions,
    ModelNotFoundError,
    ModelProvider,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
)
from .repository import ConversationRepo

log = logging.getLogger("zayona.chat")


class BusyError(Exception):
    pass


_END = object()
_CANCELLED = object()


@dataclass
class Generation:
    conversation_id: str
    content: str
    model: str
    persist_model: bool
    options: GenerationOptions


@dataclass
class _Active:
    conversation_id: str
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    cancelled: bool = False
    task_cancelled: bool = False
    event: asyncio.Event = field(default_factory=asyncio.Event)  # set on cancel; lets tool waits stop early

    def cancel_task(self) -> None:
        """Cancel the provider reader exactly once. A second cancel() would interrupt the cleanup
        that closes the connection to the model runtime and leave it generating for nobody."""
        if self.task is not None and not self.task_cancelled:
            self.task_cancelled = True
            self.task.cancel()

    def cancel(self) -> None:
        self.cancelled = True
        self.event.set()
        self.cancel_task()
        self.queue.put_nowait(_CANCELLED)  # wakes the consumer even if the task never started


def _error_code(exc: Exception) -> str:
    if isinstance(exc, ProviderUnavailable):
        return "unavailable"
    if isinstance(exc, ProviderTimeout):
        return "timeout"
    if isinstance(exc, ModelNotFoundError):
        return "model_not_found"
    return "provider_error"


class ChatService:
    def __init__(self, settings: Settings, provider: ModelProvider, session_factory: sessionmaker[Session]):
        self.settings = settings
        self.provider = provider
        self._sf = session_factory
        self._current: _Active | None = None  # one generation at a time (6 GB GPU)

    # -- request validation (runs before any response bytes are sent) ------------------------

    async def prepare(
        self,
        conversation_id: str,
        content: str,
        *,
        model: str | None = None,
        think: bool | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Generation:
        s = self.settings
        with self._sf() as session:
            repo = ConversationRepo(session)
            conv = repo.get(conversation_id)  # NotFoundError -> 404
            history = [(m.role, m.content) for m in repo.messages(conversation_id)]
            chosen = model or conv.model or s.default_model
            persist_model = bool(model) and model != conv.model
        if self._current is not None:
            raise BusyError("Another generation is already running. Wait for it or cancel it.")
        installed = {m.name for m in await self.provider.list_models()}  # ProviderUnavailable -> 503
        if chosen not in installed:
            raise ModelNotFoundError(
                f"Model '{chosen}' is not installed. Installed: {sorted(installed) or 'none'}."
            )
        options = GenerationOptions(
            num_ctx=s.num_ctx,
            temperature=s.temperature if temperature is None else temperature,
            max_tokens=max_tokens or s.max_tokens,
            think=s.think if think is None else think,
            keep_alive=s.keep_alive,
        )
        build_context(history + [("user", content)], s.system_prompt, options.num_ctx, options.max_tokens)
        return Generation(conversation_id, content, chosen, persist_model, options)

    def acquire(self, conversation_id: str) -> _Active:
        """Take the single generation slot (used by the agent engine too)."""
        if self._current is not None:
            raise BusyError("Another generation is already running. Wait for it or cancel it.")
        self._current = _Active(conversation_id)
        return self._current

    def release(self) -> None:
        self._current = None

    def cancel(self, conversation_id: str) -> bool:
        if self._current is not None and self._current.conversation_id == conversation_id:
            self._current.cancel()
            return True
        return False

    async def shutdown(self) -> None:
        if self._current is not None:
            self._current.cancel()
            await asyncio.sleep(0.05)

    # -- streaming -----------------------------------------------------------------------------

    async def run(self, g: Generation) -> AsyncIterator[dict]:
        if self._current is not None:
            yield {"type": "error", "code": "busy", "message": "Another generation is running.", "partial_saved": False}
            return
        active = _Active(g.conversation_id)
        self._current = active
        parts: list[str] = []
        saved = False
        pump: asyncio.Task | None = None
        started = time.monotonic()

        def save_reply() -> int | None:
            nonlocal saved
            saved = True
            text = "".join(parts)
            if not text:
                return None
            with self._sf() as session:
                return ConversationRepo(session).add_message(g.conversation_id, "assistant", text).id

        try:
            with self._sf() as session:
                repo = ConversationRepo(session)
                if g.persist_model:
                    repo.set_model(g.conversation_id, g.model)
                repo.add_message(g.conversation_id, "user", g.content)
                history = [(m.role, m.content) for m in repo.messages(g.conversation_id)]
            try:
                messages, dropped = build_context(
                    history, self.settings.system_prompt, g.options.num_ctx, g.options.max_tokens
                )
            except ContextTooLargeError as e:
                saved = True
                yield {"type": "error", "code": "context_too_large", "message": str(e), "partial_saved": False}
                return
            yield {
                "type": "start",
                "model": g.model,
                "context_messages": len(messages) - 1,
                "dropped_messages": dropped,
            }

            pump = asyncio.create_task(self._pump(g.model, messages, g.options, active.queue))
            active.task = pump
            deadline = time.monotonic() + self.settings.generation_timeout_s
            stats: dict = {}
            error: tuple[str, str] | None = None
            stopped: str | None = None

            while True:
                remaining = deadline - time.monotonic()
                try:
                    item = await asyncio.wait_for(active.queue.get(), max(remaining, 0.001))
                except asyncio.TimeoutError:
                    active.cancel_task()
                    error = ("timeout", f"Generation exceeded the {self.settings.generation_timeout_s:g}s limit.")
                    break
                if item is _END:
                    break
                if item is _CANCELLED:
                    stopped = "cancelled"
                    break
                if isinstance(item, ProviderError):
                    error = (_error_code(item), str(item))
                    break
                if isinstance(item, Exception):
                    log.error("Unexpected generation error", exc_info=item)
                    error = ("internal", "Unexpected error while generating. See the log.")
                    break
                chunk: ChatChunk = item
                if chunk.thinking and g.options.think:
                    yield {"type": "thinking", "content": chunk.thinking}
                if chunk.content:
                    parts.append(chunk.content)
                    yield {"type": "token", "content": chunk.content}
                if chunk.done:
                    stats = chunk.stats

            await self._stop_pump(active, pump)  # upstream connection is closed before we report back
            text = "".join(parts)
            if error:
                message_id = save_reply()
                yield {"type": "error", "code": error[0], "message": error[1], "partial_saved": message_id is not None}
            elif stopped:
                message_id = save_reply()
                yield {"type": "done", "stopped": stopped, "message_id": message_id, "stats": {}}
            elif not text:
                saved = True
                yield {
                    "type": "error",
                    "code": "empty_response",
                    "message": "The model returned no text. Try again or rephrase.",
                    "partial_saved": False,
                }
            else:
                message_id = save_reply()
                yield {"type": "done", "stopped": None, "message_id": message_id, "stats": self._stats(stats, started)}
        finally:
            try:
                await self._stop_pump(active, pump)
            except (asyncio.CancelledError, Exception):
                log.warning("Interrupted while stopping the model stream")
            self._current = None  # released only after the model runtime has been let go
            if not saved and parts:  # client disconnected / server stopping mid-reply: keep what we have
                try:
                    save_reply()
                    log.info("Saved partial reply after interruption")
                except Exception:
                    log.exception("Could not save partial reply")

    @staticmethod
    async def _stop_pump(active: _Active, pump: asyncio.Task | None) -> None:
        if pump is None:
            return
        active.cancel_task()
        if not pump.done():
            await asyncio.wait({pump}, timeout=5)

    async def _pump(self, model: str, messages: list[dict], options: GenerationOptions, queue: asyncio.Queue) -> None:
        try:
            async for chunk in self.provider.stream_chat(model, messages, options):
                queue.put_nowait(chunk)
            queue.put_nowait(_END)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # delivered to the consumer, which decides what to tell the user
            queue.put_nowait(e)

    @staticmethod
    def _stats(raw: dict, started: float) -> dict:
        out: dict = {"duration_s": round(time.monotonic() - started, 2)}
        if raw.get("eval_count"):
            out["tokens"] = raw["eval_count"]
            if raw.get("eval_duration"):
                out["tokens_per_s"] = round(raw["eval_count"] / (raw["eval_duration"] / 1e9), 1)
        if raw.get("done_reason"):
            out["done_reason"] = raw["done_reason"]
        return out
