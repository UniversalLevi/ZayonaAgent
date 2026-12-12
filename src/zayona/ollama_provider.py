"""Ollama implementation of ModelProvider (local only)."""

import json
import logging
from collections.abc import AsyncIterator

import httpx

from .config import Settings
from .provider import (
    ChatChunk,
    GenerationOptions,
    ModelInfo,
    ModelNotFoundError,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
)

log = logging.getLogger("zayona.ollama")


class _ThinkUnsupported(Exception):
    """Internal: model rejected the `think` parameter."""


def _map_error(exc: httpx.HTTPError, base_url: str) -> ProviderError:
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return ProviderUnavailable(
            f"Cannot connect to Ollama at {base_url}. Start the Ollama app or run 'ollama serve'."
        )
    if isinstance(exc, httpx.TimeoutException):
        return ProviderTimeout("Ollama stopped responding (timed out waiting for the model).")
    return ProviderError(f"Ollama request failed: {exc}")


def _error_text(raw: bytes) -> str:
    try:
        data = json.loads(raw)
        return str(data.get("error", "")) if isinstance(data, dict) else ""
    except ValueError:
        return raw.decode("utf-8", "replace")[:200]


class OllamaProvider:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._base = settings.ollama_url
        self._short = settings.ollama_timeout_s
        self._client = httpx.AsyncClient(
            base_url=self._base,
            transport=transport,
            timeout=httpx.Timeout(
                connect=settings.ollama_timeout_s,
                read=settings.generation_idle_timeout_s,
                write=10.0,
                pool=10.0,
            ),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_models(self, *, quick: bool = False) -> list[ModelInfo]:
        """List installed models.

        `/api/tags` itself is cheap, but Ollama answers it on the same request queue as actual
        generation -- while it's mid-inference on a 6 GB card, this call can sit behind that
        work far longer than the "is Ollama even reachable" probe this timeout was designed for.
        `quick=True` (health checks, doctor) keeps the short connect-style timeout; the default
        (used before every real chat/agent turn in chat.py's prepare()) tolerates Ollama being
        briefly busy instead of misreporting that as "Ollama stopped responding".
        """
        timeout = self._short if quick else max(self._short, 30.0)
        try:
            resp = await self._client.get("/api/tags", timeout=timeout)
            resp.raise_for_status()
            return [ModelInfo(m["name"], m.get("size", 0)) for m in resp.json().get("models", [])]
        except httpx.HTTPError as e:
            raise _map_error(e, self._base) from e
        except (ValueError, KeyError) as e:
            raise ProviderError("Ollama returned an unreadable model list.") from e

    async def load(self, model: str, keep_alive: str) -> None:
        """Load a model into memory without generating anything (an empty prompt just loads it)."""
        try:
            resp = await self._client.post("/api/generate", json={"model": model, "keep_alive": keep_alive})
            if resp.status_code == 404:
                raise ModelNotFoundError(f"Model '{model}' is not installed.")
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise _map_error(e, self._base) from e

    async def unload(self, model: str) -> None:
        try:
            resp = await self._client.post(
                "/api/generate", json={"model": model, "keep_alive": 0}, timeout=self._short
            )
            if resp.status_code == 404:
                raise ModelNotFoundError(f"Model '{model}' is not installed.")
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise _map_error(e, self._base) from e

    async def stream_chat(
        self, model: str, messages: list[dict], options: GenerationOptions, tools: list[dict] | None = None
    ) -> AsyncIterator[ChatChunk]:
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "think": options.think,
            "keep_alive": options.keep_alive,
            "options": {
                "num_ctx": options.num_ctx,
                "temperature": options.temperature,
                "num_predict": options.max_tokens,
            },
        }
        if tools:
            payload["tools"] = tools
        try:
            async for chunk in self._stream(payload):
                yield chunk
        except _ThinkUnsupported:
            log.info("Model %s does not support 'think'; retrying without it", model)
            payload.pop("think")
            async for chunk in self._stream(payload):
                yield chunk

    async def _stream(self, payload: dict) -> AsyncIterator[ChatChunk]:
        finished = False
        try:
            async with self._client.stream("POST", "/api/chat", json=payload) as resp:
                if resp.status_code != 200:
                    msg = _error_text(await resp.aread())
                    if resp.status_code == 404:
                        raise ModelNotFoundError(msg or f"Model '{payload['model']}' is not installed.")
                    if resp.status_code == 400 and payload.get("think") is False and "think" in msg.lower():
                        raise _ThinkUnsupported
                    if resp.status_code == 400 and "tools" in msg.lower():
                        raise ProviderError(f"Model '{payload['model']}' does not support tools: {msg}")
                    raise ProviderError(f"Ollama returned HTTP {resp.status_code}: {msg}")
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError as e:
                        raise ProviderError("Ollama sent an unreadable response.") from e
                    if "error" in obj:
                        raise ProviderError(str(obj["error"]))
                    message = obj.get("message") or {}
                    done = bool(obj.get("done"))
                    finished = finished or done
                    calls = []
                    for tc in message.get("tool_calls") or []:
                        fn = tc.get("function") or {}
                        args = fn.get("arguments")
                        if isinstance(args, str):  # some models send JSON text instead of an object
                            try:
                                args = json.loads(args)
                            except ValueError:
                                args = {"_raw": args}
                        calls.append({"name": str(fn.get("name", "")), "arguments": args if isinstance(args, dict) else {}})
                    yield ChatChunk(
                        tool_calls=calls,
                        content=message.get("content") or "",
                        thinking=message.get("thinking") or "",
                        done=done,
                        stats={
                            k: obj[k]
                            for k in (
                                "eval_count",
                                "eval_duration",
                                "prompt_eval_count",
                                "load_duration",
                                "done_reason",
                            )
                            if k in obj
                        }
                        if done
                        else {},
                    )
        except httpx.HTTPError as e:
            raise _map_error(e, self._base) from e
        if not finished:
            raise ProviderError("Ollama closed the connection before the reply finished.")
