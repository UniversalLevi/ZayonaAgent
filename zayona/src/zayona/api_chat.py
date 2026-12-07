"""Chat (Server-Sent Events) and model management endpoints."""

import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    model: Annotated[str, StringConstraints(max_length=100)] | None = None
    think: bool | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=16, le=8192)


class UnloadRequest(BaseModel):
    model: Annotated[str, StringConstraints(max_length=100)] | None = None


async def _sse(events: AsyncIterator[dict]) -> AsyncIterator[str]:
    try:
        async for event in events:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        await events.aclose()


@router.post("/conversations/{conversation_id}/chat")
async def chat(conversation_id: str, body: ChatRequest, request: Request):
    service = request.app.state.chat
    generation = await service.prepare(
        conversation_id,
        body.content,
        model=body.model,
        think=body.think,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
    )
    return StreamingResponse(
        _sse(service.run(generation)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/conversations/{conversation_id}/cancel")
async def cancel(conversation_id: str, request: Request):
    return {"cancelled": request.app.state.chat.cancel(conversation_id)}


@router.get("/models")
async def list_models(request: Request):
    models = await request.app.state.provider.list_models()
    return {
        "default_model": request.app.state.settings.default_model,
        "models": [{"name": m.name, "size_bytes": m.size_bytes} for m in models],
    }


@router.post("/models/load")
async def load_model(body: UnloadRequest, request: Request):
    """Warm a model up so the first reply is fast. Blocks until loaded (clients call it in the background)."""
    settings = request.app.state.settings
    model = body.model or settings.default_model
    await request.app.state.provider.load(model, settings.keep_alive)
    return {"loaded": model}


@router.post("/models/unload")
async def unload_model(body: UnloadRequest, request: Request):
    model = body.model or request.app.state.settings.default_model
    await request.app.state.provider.unload(model)
    return {"unloaded": model}
