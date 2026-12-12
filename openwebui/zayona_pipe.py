"""
title: Zayona Agent
author: Zayona
description: >
    Bridges Open WebUI's chat to your local Zayona Agent backend (not the generic Ollama
    connection). Tool activity, approvals, memory and skill usage all surface in-chat:
    tool calls show as status updates, and anything that needs your approval (editing a
    file, running a command, browsing) pops up as an in-chat Confirm/Cancel instead of
    silently happening or silently failing.
version: 0.1.0
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncGenerator, Awaitable, Callable

import httpx
from pydantic import BaseModel, Field

# One Open WebUI chat maps to one Zayona conversation. Open WebUI reloads this module per
# request in some deployments, so this cache is best-effort: if it's empty we just create a
# fresh Zayona conversation and tag it below, same as a brand-new chat.
_CHAT_TO_CONVERSATION: dict[str, str] = {}


class Pipe:
    class Valves(BaseModel):
        ZAYONA_BASE_URL: str = Field(
            default="http://127.0.0.1:8765",
            description="Where the Zayona backend is listening (zayona start prints this).",
        )
        USE_TOOLS: bool = Field(
            default=True,
            description="Let the agent use its tools (files, commands, browser, memory, skills). "
            "Anything beyond reading still asks you to confirm in-chat.",
        )
        THINK: bool = Field(
            default=False,
            description="Ask the model to show its reasoning stream, for models that support it.",
        )
        MODEL_OVERRIDE: str = Field(
            default="",
            description="Force a specific Ollama model for every turn (e.g. qwen2.5-coder:3b). "
            "Leave blank to use Zayona's own default model / the conversation's remembered model.",
        )
        REQUEST_TIMEOUT_S: float = Field(
            default=300.0,
            description="How long to wait for the backend before giving up on a turn.",
        )

    def __init__(self):
        self.type = "pipe"
        self.id = "zayona_agent"
        self.name = "Zayona Agent"
        self.valves = self.Valves()

    # -- Open WebUI calls this to get/refresh the model list for this pipe -----------------
    async def pipes(self) -> list[dict]:
        return [{"id": "zayona_agent", "name": "Zayona Agent"}]

    # ----------------------------------------------------------------------------------------
    async def _ensure_conversation(self, client: httpx.AsyncClient, chat_id: str) -> str:
        conv_id = _CHAT_TO_CONVERSATION.get(chat_id)
        if conv_id:
            r = await client.get(f"/conversations/{conv_id}")
            if r.status_code == 200:
                return conv_id
        r = await client.post("/conversations", json={})
        r.raise_for_status()
        conv_id = r.json()["id"]
        _CHAT_TO_CONVERSATION[chat_id] = conv_id
        return conv_id

    async def _status(self, emitter, description: str, done: bool = False) -> None:
        if emitter is None:
            return
        await emitter({"type": "status", "data": {"description": description, "done": done}})

    async def _confirm(self, caller, title: str, message: str) -> bool:
        if caller is None:
            # No interactive channel available (e.g. an API client, not the live Open WebUI chat
            # tab) -- fail safe and deny, rather than silently letting a write/command through.
            return False
        try:
            result = await caller({"type": "confirmation", "data": {"title": title, "message": message}})
        except Exception:
            return False  # timed out or the tab closed; Zayona's own approval timeout will also fire
        if isinstance(result, dict):
            return bool(result.get("value", False))
        return bool(result)

    def _last_user_text(self, messages: list[dict]) -> str:
        for m in reversed(messages):
            if m.get("role") == "user":
                content = m.get("content")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):  # multimodal content blocks
                    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                    return "\n".join(p for p in parts if p)
        return ""

    def _handle_internal_task(self, task: str, body: dict) -> str:
        """A fast, local answer for Open WebUI's own background tasks (never sent to Zayona).

        "title_generation"/"tags_generation"/"follow_up_generation" etc. ask for a short label
        derived from the conversation, not a real agent turn, and Open WebUI expects a plain
        string (sometimes JSON) back immediately. Answering locally keeps these off Zayona's
        single generation slot so they can never 409 against (or delay) the real reply.
        """
        text = self._last_user_text(body.get("messages") or [])
        title = (text.strip().splitlines() or [""])[0][:60] or "New chat"
        if task == "title_generation":
            return json.dumps({"title": title})
        if task == "tags_generation":
            return json.dumps({"tags": []})
        # Unknown/other housekeeping task (follow-ups, autocomplete, ...): a harmless empty
        # reply is always safe here, since none of these are shown as the chat's real answer.
        return ""

    # ----------------------------------------------------------------------------------------
    async def pipe(
        self,
        body: dict,
        __user__: dict | None = None,
        __event_emitter__: Callable[[dict], Awaitable[None]] | None = None,
        __event_call__: Callable[[dict], Awaitable[Any]] | None = None,
        __metadata__: dict | None = None,
    ) -> AsyncGenerator[str, None]:
        # Open WebUI calls every pipe/model for its own internal housekeeping too -- generating
        # a chat title, generating tags/follow-ups, autocompletion -- often firing one of these
        # in the background on the very first message of a new chat, racing the real reply for
        # Zayona's single generation slot (one at a time: this is a 6 GB GPU). Those tasks ask
        # for a quick, Zayona-free text answer, not the agent, so handle them locally and never
        # forward them to the backend.
        task = (__metadata__ or {}).get("task")
        if task:
            yield self._handle_internal_task(task, body)
            return

        messages = body.get("messages") or []
        text = self._last_user_text(messages)
        if not text.strip():
            yield "Say something and I'll pass it to the agent."
            return

        chat_id = (__metadata__ or {}).get("chat_id") or "default"
        base_url = self.valves.ZAYONA_BASE_URL.rstrip("/")

        async with httpx.AsyncClient(base_url=base_url, timeout=self.valves.REQUEST_TIMEOUT_S) as client:
            try:
                conv_id = await self._ensure_conversation(client, chat_id)
            except httpx.HTTPError as e:
                yield f"Couldn't reach Zayona at {base_url} ({e}). Is `zayona start` running?"
                return

            payload: dict[str, Any] = {"content": text}
            if self.valves.MODEL_OVERRIDE.strip():
                payload["model"] = self.valves.MODEL_OVERRIDE.strip()
            if self.valves.THINK:
                payload["think"] = True

            path = f"/conversations/{conv_id}/agent" if self.valves.USE_TOOLS else f"/conversations/{conv_id}/chat"
            full_text = ""
            thinking_open = False

            # A 409 here means Zayona's single generation slot (one at a time: 6 GB GPU) was
            # still held by another turn when this one tried to start -- most likely two real
            # messages sent in quick succession, or an older Open WebUI build that doesn't tag
            # its background tasks the way the check above expects. Either way the slot is
            # usually free again within a couple of seconds, so retry briefly before giving up.
            attempts_left = 3
            try:
                while True:
                    async with client.stream("POST", path, json=payload) as resp:
                        if resp.status_code == 409 and attempts_left > 1:
                            await resp.aread()
                            attempts_left -= 1
                            await asyncio.sleep(1.5)
                            continue
                        if resp.status_code != 200:
                            detail = (await resp.aread()).decode("utf-8", "replace")
                            yield f"Zayona returned an error ({resp.status_code}): {detail[:500]}"
                            return
                        async for line in resp.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            try:
                                ev = json.loads(line[len("data: "):])
                            except json.JSONDecodeError:
                                continue
                            etype = ev.get("type")

                            if etype == "start":
                                await self._status(__event_emitter__, f"Zayona is thinking ({ev.get('model', 'default model')})...")

                            elif etype == "thinking":
                                if not thinking_open:
                                    thinking_open = True
                                    await self._status(__event_emitter__, "Reasoning...")

                            elif etype == "token":
                                full_text += ev.get("content", "")
                                yield ev.get("content", "")

                            elif etype == "tool_call":
                                name = ev.get("name", "tool")
                                await self._status(__event_emitter__, f"Running {name}...")

                            elif etype == "approval_required":
                                summary = ev.get("summary") or f"run {ev.get('name')}"
                                preview = ev.get("preview")
                                message = summary if not preview else f"{summary}\n\n{preview[:1500]}"
                                await self._status(__event_emitter__, f"Waiting for your approval: {summary}")
                                approved = await self._confirm(__event_call__, "Zayona wants to do this", message)
                                try:
                                    await client.post(
                                        f"/approvals/{ev['approval_id']}",
                                        json={"approve": approved},
                                        timeout=10.0,
                                    )
                                except httpx.HTTPError:
                                    pass  # the backend's own timeout will deny it if this didn't land
                                await self._status(
                                    __event_emitter__,
                                    "Approved, continuing..." if approved else "Denied; continuing without it.",
                                )

                            elif etype == "tool_result":
                                name = ev.get("name", "tool")
                                ok = "done" if ev.get("ok") else "failed"
                                await self._status(__event_emitter__, f"{name}: {ok}")

                            elif etype == "error":
                                await self._status(__event_emitter__, f"Error: {ev.get('message', 'unknown error')}", done=True)
                                if not full_text:
                                    yield f"\n\n**Zayona hit an error:** {ev.get('message', 'unknown error')}"

                            elif etype == "done":
                                await self._status(__event_emitter__, "Done.", done=True)
                        return
            except httpx.HTTPError as e:
                if full_text:
                    yield f"\n\nLost the connection to Zayona mid-reply ({e})."
                else:
                    yield f"Couldn't reach Zayona at {base_url} ({e}). Is `zayona start` running?"
