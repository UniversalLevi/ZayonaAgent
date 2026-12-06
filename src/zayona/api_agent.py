"""Agent endpoints: tool list, streaming agent runs, approvals, run history."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

router = APIRouter()


class AgentRequest(BaseModel):
    content: str = Field(min_length=1, max_length=20000)
    model: str | None = None
    think: bool | None = None


class Decision(BaseModel):
    approve: bool


@router.get("/tools")
async def list_tools(request: Request):
    return [t.public() for t in request.app.state.registry.all()]


@router.post("/conversations/{conversation_id}/agent")
async def run_agent(conversation_id: str, body: AgentRequest, request: Request):
    agent = request.app.state.agent
    gen = await request.app.state.chat.prepare(conversation_id, body.content, model=body.model, think=body.think)

    async def events():
        async for ev in agent.run(gen):
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/approvals")
async def pending_approvals(request: Request):
    return request.app.state.agent.pending_approvals()


@router.post("/approvals/{approval_id}")
async def decide(approval_id: str, body: Decision, request: Request):
    from fastapi import HTTPException

    if not request.app.state.agent.decide(approval_id, body.approve):
        raise HTTPException(404, "No such pending approval (it may have timed out or already been answered).")
    return {"approved": body.approve}


@router.get("/conversations/{conversation_id}/runs")
async def list_runs(conversation_id: str, request: Request):
    return request.app.state.agent.runs(conversation_id)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    return request.app.state.agent.run_detail(run_id)
