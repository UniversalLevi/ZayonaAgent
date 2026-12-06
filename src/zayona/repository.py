"""Repository layer. Each write commits, and rolls back and re-raises on database errors."""

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .models import ROLES, Conversation, Message, Setting, utcnow

log = logging.getLogger("zayona.repository")
DEFAULT_TITLE = "New conversation"


class NotFoundError(Exception):
    pass


def _clean_title(title: str) -> str:
    title = title.strip()
    if not title or len(title) > 200:
        raise ValueError("title must be 1-200 characters")
    return title


class _Repo:
    def __init__(self, session: Session):
        self.s = session

    def _commit(self) -> None:
        try:
            self.s.commit()
        except SQLAlchemyError:
            self.s.rollback()
            log.exception("Database write failed; rolled back")
            raise


class ConversationRepo(_Repo):
    def create(self, title: str | None = None, model: str | None = None) -> Conversation:
        conv = Conversation(title=_clean_title(title) if title else DEFAULT_TITLE, model=model)
        self.s.add(conv)
        self._commit()
        return conv

    def get(self, conversation_id: str) -> Conversation:
        conv = self.s.get(Conversation, conversation_id)
        if conv is None:
            raise NotFoundError(f"Conversation {conversation_id} not found")
        return conv

    def list_with_counts(self, limit: int = 50, offset: int = 0) -> list[tuple[Conversation, int]]:
        stmt = (
            select(Conversation, func.count(Message.id))
            .outerjoin(Message, Message.conversation_id == Conversation.id)
            .group_by(Conversation.id)
            .order_by(Conversation.updated_at.desc(), Conversation.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return [(c, n) for c, n in self.s.execute(stmt).all()]

    def message_count(self, conversation_id: str) -> int:
        return self.s.scalar(
            select(func.count(Message.id)).where(Message.conversation_id == conversation_id)
        ) or 0

    def rename(self, conversation_id: str, title: str) -> Conversation:
        conv = self.get(conversation_id)
        conv.title = _clean_title(title)
        conv.updated_at = utcnow()
        self._commit()
        return conv

    def set_model(self, conversation_id: str, model: str) -> Conversation:
        conv = self.get(conversation_id)
        conv.model = model
        conv.updated_at = utcnow()
        self._commit()
        return conv

    def delete(self, conversation_id: str) -> None:
        conv = self.get(conversation_id)
        self.s.delete(conv)
        self._commit()

    def add_message(self, conversation_id: str, role: str, content: str) -> Message:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if not content:
            raise ValueError("content must not be empty")
        conv = self.get(conversation_id)
        msg = Message(conversation_id=conversation_id, role=role, content=content)
        self.s.add(msg)
        conv.updated_at = utcnow()
        self._commit()
        return msg

    def messages(self, conversation_id: str, limit: int | None = None, offset: int = 0) -> list[Message]:
        self.get(conversation_id)
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.id)
            .offset(offset)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.s.scalars(stmt))


class SettingsRepo(_Repo):
    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.s.get(Setting, key)
        return row.value if row else default

    def set(self, key: str, value: str) -> None:
        row = self.s.get(Setting, key)
        if row:
            row.value, row.updated_at = value, utcnow()
        else:
            self.s.add(Setting(key=key, value=value))
        self._commit()

    def all(self) -> dict[str, str]:
        return {s.key: s.value for s in self.s.scalars(select(Setting).order_by(Setting.key))}
