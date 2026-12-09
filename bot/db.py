"""Моделі бази даних (SQLAlchemy 2, async)."""
from __future__ import annotations

import enum
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, BigInteger, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Role(str, enum.Enum):
    admin = "admin"
    manager = "manager"
    worker = "worker"


ROLE_TITLES = {
    Role.admin: "Адміністратор",
    Role.manager: "Керівник / майстер",
    Role.worker: "Працівник",
}


class Status(str, enum.Enum):
    open = "open"
    in_progress = "in_progress"
    done = "done"
    rejected = "rejected"


STATUS_TITLES = {
    Status.open: "🔴 Відкрито",
    Status.in_progress: "🟡 В роботі",
    Status.done: "🟢 Виконано",
    Status.rejected: "⚪ Відхилено",
}

SEVERITY_TITLES = {
    "low": "низька",
    "medium": "середня",
    "high": "висока",
    "critical": "критична",
}


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[str | None] = mapped_column(String(100))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.worker)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def title(self) -> str:
        name = self.full_name or (f"@{self.username}" if self.username else str(self.tg_id))
        return name

    @property
    def can_manage(self) -> bool:
        return self.role in (Role.admin, Role.manager)


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    role: Mapped[Role] = mapped_column(Enum(Role))
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    used_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    part_name: Mapped[str] = mapped_column(String(300), default="")
    photo_ids: Mapped[list[str]] = mapped_column(JSON, default=list)

    # Результат AI-аналізу фото
    ai_summary: Mapped[str] = mapped_column(Text, default="")
    ai_defect_type: Mapped[str] = mapped_column(String(200), default="")
    ai_severity: Mapped[str] = mapped_column(String(20), default="")
    ai_causes: Mapped[list[str]] = mapped_column(JSON, default=list)
    ai_recommendations: Mapped[list[str]] = mapped_column(JSON, default=list)

    # Від автора
    description: Mapped[str] = mapped_column(Text, default="")
    proposal: Mapped[str] = mapped_column(Text, default="")

    status: Mapped[Status] = mapped_column(Enum(Status), default=Status.open, index=True)
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    author: Mapped[User] = relationship(foreign_keys=[author_id], lazy="joined")
    resolved_by: Mapped[User | None] = relationship(foreign_keys=[resolved_by_id], lazy="joined")
    events: Mapped[list["ReportEvent"]] = relationship(
        back_populates="report", order_by="ReportEvent.id", lazy="selectin"
    )


class ReportEvent(Base):
    """Історія змін звіту: зміна статусу, коментарі."""

    __tablename__ = "report_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(30))  # created / status / comment
    status: Mapped[Status | None] = mapped_column(Enum(Status))
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    report: Mapped[Report] = relationship(back_populates="events")
    user: Mapped[User] = relationship(lazy="joined")


class KnowledgeDoc(Base):
    """Документ бази знань: орг. структура, посадові інструкції, процеси."""

    __tablename__ = "knowledge_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    file_id: Mapped[str | None] = mapped_column(String(300))  # оригінал у Telegram
    uploaded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


def make_engine(url: str) -> AsyncEngine:
    if url.startswith("sqlite") and ":///" in url:
        path = url.split(":///", 1)[1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
    return create_async_engine(url)


async def init_db(engine: AsyncEngine) -> async_sessionmaker:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)
