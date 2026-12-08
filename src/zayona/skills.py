"""Skills — named, reusable prompt templates stored in the database."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .models import Base, UTCDateTime, utcnow


class Skill(Base):
    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    tools_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    @property
    def tools(self) -> list[str]:
        return json.loads(self.tools_json)

    @tools.setter
    def tools(self, value: list[str]) -> None:
        self.tools_json = json.dumps(value)


class SkillStore:
    """CRUD for skills."""

    def __init__(self, engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------------ helpers
    def _session(self) -> Session:
        from sqlalchemy.orm import Session as _Session
        return _Session(self._engine)

    def _get_or_404(self, session: Session, skill_id: str) -> Skill:
        sk = session.get(Skill, skill_id)
        if sk is None:
            raise KeyError(f"Skill not found: {skill_id}")
        return sk

    # ------------------------------------------------------------------ CRUD
    def create(self, *, name: str, prompt: str, description: str = "",
               system_prompt: str | None = None, tools: list[str] | None = None) -> Skill:
        if not name.strip():
            raise ValueError("Skill name cannot be blank")
        if not prompt.strip():
            raise ValueError("Skill prompt cannot be blank")
        with self._session() as s:
            sk = Skill(
                name=name.strip(),
                description=description,
                prompt=prompt,
                system_prompt=system_prompt,
                tools_json=json.dumps(tools or []),
            )
            s.add(sk)
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                raise ValueError(f"A skill named {name.strip()!r} already exists") from None
            s.refresh(sk)
            return sk

    def list(self) -> list[Skill]:
        with self._session() as s:
            return s.execute(select(Skill).order_by(Skill.name)).scalars().all()

    def get(self, skill_id: str) -> Skill:
        with self._session() as s:
            return self._get_or_404(s, skill_id)

    def get_by_name(self, name: str) -> Skill | None:
        with self._session() as s:
            return s.execute(select(Skill).where(Skill.name == name)).scalar_one_or_none()

    def update(self, skill_id: str, **fields) -> Skill:
        allowed = {"name", "description", "prompt", "system_prompt", "tools"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unknown fields: {bad}")
        with self._session() as s:
            sk = self._get_or_404(s, skill_id)
            for k, v in fields.items():
                if k == "tools":
                    sk.tools_json = json.dumps(v)
                else:
                    setattr(sk, k, v)
            sk.updated_at = utcnow()
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                raise ValueError(f"A skill named {fields.get('name')!r} already exists") from None
            s.refresh(sk)
            return sk

    def delete(self, skill_id: str) -> None:
        with self._session() as s:
            sk = self._get_or_404(s, skill_id)
            s.delete(sk)
            s.commit()
