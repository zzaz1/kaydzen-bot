"""Робота з даними: користувачі, запрошення, звіти, статистика."""
from __future__ import annotations

import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Invite, Report, ReportEvent, Role, Status, User, utcnow

PAGE_SIZE = 8


# ---------- Користувачі ----------

async def get_user(s: AsyncSession, tg_id: int) -> User | None:
    return await s.scalar(select(User).where(User.tg_id == tg_id))


async def get_user_by_id(s: AsyncSession, user_id: int) -> User | None:
    return await s.get(User, user_id)


async def upsert_user(
    s: AsyncSession, tg_id: int, full_name: str, username: str | None, role: Role | None = None
) -> User:
    user = await get_user(s, tg_id)
    if user is None:
        user = User(tg_id=tg_id, full_name=full_name, username=username, role=role or Role.worker)
        s.add(user)
    else:
        user.username = username
        if not user.full_name:
            user.full_name = full_name
        if role is not None:
            user.role = role
            user.is_active = True
    await s.flush()
    return user


async def list_users(s: AsyncSession) -> list[User]:
    return list(await s.scalars(select(User).order_by(User.is_active.desc(), User.role, User.full_name)))


async def list_managers(s: AsyncSession) -> list[User]:
    return list(
        await s.scalars(
            select(User).where(User.is_active.is_(True), User.role.in_([Role.admin, Role.manager]))
        )
    )


# ---------- Запрошення ----------

async def create_invite(s: AsyncSession, role: Role, created_by: User) -> Invite:
    inv = Invite(code=secrets.token_urlsafe(9), role=role, created_by_id=created_by.id)
    s.add(inv)
    await s.flush()
    return inv


async def use_invite(
    s: AsyncSession, code: str, tg_id: int, full_name: str, username: str | None
) -> User | None:
    inv = await s.scalar(select(Invite).where(Invite.code == code, Invite.used_by_id.is_(None)))
    if inv is None:
        return None
    user = await upsert_user(s, tg_id, full_name, username, role=inv.role)
    inv.used_by_id = user.id
    inv.used_at = utcnow()
    await s.flush()
    return user


# ---------- Звіти ----------

async def create_report(s: AsyncSession, author: User, **fields) -> Report:
    report = Report(author_id=author.id, **fields)
    s.add(report)
    await s.flush()
    s.add(ReportEvent(report_id=report.id, user_id=author.id, action="created", status=Status.open))
    await s.flush()
    return report


async def get_report(s: AsyncSession, report_id: int) -> Report | None:
    return await s.get(Report, report_id)


def _filter(stmt, flt: str, user: User):
    if flt == "mine":
        return stmt.where(Report.author_id == user.id)
    if flt in Status.__members__:
        return stmt.where(Report.status == Status(flt))
    if flt == "active":
        return stmt.where(Report.status.in_([Status.open, Status.in_progress]))
    return stmt


async def list_reports(
    s: AsyncSession, user: User, flt: str = "all", page: int = 0
) -> tuple[list[Report], int]:
    total = await s.scalar(_filter(select(func.count(Report.id)), flt, user)) or 0
    stmt = _filter(select(Report), flt, user).order_by(Report.id.desc())
    stmt = stmt.offset(page * PAGE_SIZE).limit(PAGE_SIZE)
    return list((await s.scalars(stmt)).unique()), total


async def set_status(
    s: AsyncSession, report: Report, user: User, status: Status, comment: str = ""
) -> None:
    report.status = status
    if status in (Status.done, Status.rejected):
        report.resolved_at = utcnow()
        report.resolved_by_id = user.id
        if comment:
            report.resolution = comment
    else:
        report.resolved_at = None
        report.resolved_by_id = None
    s.add(ReportEvent(report_id=report.id, user_id=user.id, action="status", status=status, comment=comment))
    await s.flush()


async def add_comment(s: AsyncSession, report: Report, user: User, text: str) -> None:
    s.add(ReportEvent(report_id=report.id, user_id=user.id, action="comment", comment=text))
    await s.flush()


async def all_reports(s: AsyncSession, since: datetime | None = None) -> list[Report]:
    stmt = select(Report).order_by(Report.id)
    if since:
        stmt = stmt.where(Report.created_at >= since)
    return list((await s.scalars(stmt)).unique())


# ---------- Статистика ----------

@dataclass
class Stats:
    total: int = 0
    by_status: Counter = field(default_factory=Counter)
    by_severity: Counter = field(default_factory=Counter)
    by_type: Counter = field(default_factory=Counter)
    by_author: Counter = field(default_factory=Counter)
    overdue: list[Report] = field(default_factory=list)
    avg_resolve_hours: float | None = None
    last_30_days: int = 0


def compute_stats(reports: list[Report], overdue_days: int, now: datetime | None = None) -> Stats:
    now = now or utcnow()
    st = Stats(total=len(reports))
    durations: list[float] = []
    for r in reports:
        st.by_status[r.status] += 1
        if r.ai_severity:
            st.by_severity[r.ai_severity] += 1
        if r.ai_defect_type:
            st.by_type[r.ai_defect_type.strip().lower()] += 1
        st.by_author[r.author.title] += 1
        if r.created_at >= now - timedelta(days=30):
            st.last_30_days += 1
        if r.status == Status.done and r.resolved_at:
            durations.append((r.resolved_at - r.created_at).total_seconds() / 3600)
        if r.status in (Status.open, Status.in_progress) and r.created_at < now - timedelta(days=overdue_days):
            st.overdue.append(r)
    if durations:
        st.avg_resolve_hours = sum(durations) / len(durations)
    return st
