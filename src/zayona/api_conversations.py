"""Conversation and message endpoints (local use only)."""

from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from .repository import ConversationRepo
from .schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationOut,
    ConversationUpdate,
    MessageCreate,
    MessageOut,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_repo(session: Session = Depends(get_session)) -> ConversationRepo:
    return ConversationRepo(session)


def _out(conv, count: int) -> ConversationOut:
    return ConversationOut(
        id=conv.id,
        title=conv.title,
        model=conv.model,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=count,
    )


@router.post("", status_code=201, response_model=ConversationOut)
def create_conversation(body: ConversationCreate, repo: ConversationRepo = Depends(get_repo)):
    conv = repo.create(body.title, body.model)
    return _out(conv, 0)


@router.get("", response_model=list[ConversationOut])
def list_conversations(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    repo: ConversationRepo = Depends(get_repo),
):
    return [_out(c, n) for c, n in repo.list_with_counts(limit, offset)]


@router.get("/{conversation_id}", response_model=ConversationDetail)
def get_conversation(conversation_id: str, repo: ConversationRepo = Depends(get_repo)):
    conv = repo.get(conversation_id)
    msgs = repo.messages(conversation_id)
    return ConversationDetail(**_out(conv, len(msgs)).model_dump(), messages=msgs)


@router.patch("/{conversation_id}", response_model=ConversationOut)
def update_conversation(
    conversation_id: str, body: ConversationUpdate, repo: ConversationRepo = Depends(get_repo)
):
    conv = repo.get(conversation_id)
    if body.title is not None:
        conv = repo.rename(conversation_id, body.title)
    if body.model is not None:
        conv = repo.set_model(conversation_id, body.model)
    return _out(conv, repo.message_count(conversation_id))


@router.delete("/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, repo: ConversationRepo = Depends(get_repo)):
    repo.delete(conversation_id)
    return Response(status_code=204)


@router.post("/{conversation_id}/messages", status_code=201, response_model=MessageOut)
def add_message(conversation_id: str, body: MessageCreate, repo: ConversationRepo = Depends(get_repo)):
    return repo.add_message(conversation_id, body.role, body.content)


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
def list_messages(
    conversation_id: str,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    repo: ConversationRepo = Depends(get_repo),
):
    return repo.messages(conversation_id, limit, offset)
