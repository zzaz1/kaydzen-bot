"""Аналітика: статистика, прострочені звіти, AI-аналіз журналу, експорт CSV."""
from __future__ import annotations

import csv
import io
import logging
from datetime import timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from .. import repo
from ..ai import AIUnavailable, Analyzer
from ..config import Settings
from ..db import SEVERITY_TITLES, STATUS_TITLES, Status, User, utcnow
from ..ui import BTN_STATS, short, split_text

log = logging.getLogger(__name__)
router = Router(name="stats")

AI_LIMIT = 300  # скільки останніх звітів максимум віддавати в AI-аналіз


def _kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤖 AI-аналіз за 30 днів", callback_data="ai:30")],
        [InlineKeyboardButton(text="🤖 AI-аналіз за весь час", callback_data="ai:0")],
        [InlineKeyboardButton(text="📥 Експорт у CSV (Excel)", callback_data="csv")],
    ])


@router.message(F.text == BTN_STATS)
async def stats(message: Message, session: AsyncSession, user: User, settings: Settings):
    if not user.can_manage:
        await message.answer("Аналітика доступна керівникам.")
        return
    reports = await repo.all_reports(session)
    st = repo.compute_stats(reports, settings.overdue_days)
    done = st.by_status[Status.done]
    closed = done + st.by_status[Status.rejected]
    lines = [
        "📊 <b>Аналітика</b>",
        f"Всього звітів: <b>{st.total}</b> (за 30 днів: {st.last_30_days})",
        "",
        *[f"{STATUS_TITLES[s]}: {st.by_status[s]}" for s in Status],
    ]
    if st.total:
        lines.append(f"\nВиконано: <b>{done * 100 // st.total}%</b>, закрито всього: {closed}")
    if st.avg_resolve_hours is not None:
        h = st.avg_resolve_hours
        lines.append(f"Середній час виправлення: <b>{h / 24:.1f} дн.</b>" if h >= 48 else
                     f"Середній час виправлення: <b>{h:.1f} год.</b>")
    if st.by_severity:
        lines.append("\n<b>За серйозністю (AI):</b>")
        for sev in ("critical", "high", "medium", "low"):
            if st.by_severity[sev]:
                lines.append(f"• {SEVERITY_TITLES[sev]}: {st.by_severity[sev]}")
    if st.by_type:
        lines.append("\n<b>Найчастіші дефекти:</b>")
        lines += [f"• {escape(t)}: {n}" for t, n in st.by_type.most_common(5)]
    if st.by_author:
        lines.append("\n<b>Найактивніші автори:</b>")
        lines += [f"• {escape(a)}: {n}" for a, n in st.by_author.most_common(5)]
    if st.overdue:
        lines.append(f"\n⏰ <b>Прострочені (відкриті понад {settings.overdue_days} дн.): {len(st.overdue)}</b>")
        for r in st.overdue[:10]:
            lines.append(f"• #{r.id} {escape(short(r.part_name or r.ai_defect_type or r.description, 40))}"
                         f" — {(utcnow() - r.created_at).days} дн.")
    await message.answer("\n".join(lines), reply_markup=_kb())


@router.callback_query(F.data.startswith("ai:"))
async def ai_journal(cb: CallbackQuery, session: AsyncSession, user: User, analyzer: Analyzer, bot: Bot):
    if not user.can_manage:
        await cb.answer("Лише для керівників", show_alert=True)
        return
    days = int(cb.data.split(":")[1])
    since = utcnow() - timedelta(days=days) if days else None
    reports = (await repo.all_reports(session, since))[-AI_LIMIT:]
    if not reports:
        await cb.answer("Немає звітів за цей період", show_alert=True)
        return
    await cb.answer()
    wait = await cb.message.answer(f"🔎 Аналізую {len(reports)} звітів…")
    await bot.send_chat_action(cb.message.chat.id, ChatAction.TYPING)
    try:
        text = await analyzer.analyze_journal(reports)
    except AIUnavailable as e:
        await wait.edit_text(f"⚠️ AI-аналіз недоступний: {escape(str(e))}")
        return
    except Exception:
        log.exception("Помилка AI-аналізу журналу")
        await wait.edit_text("⚠️ Не вдалося виконати AI-аналіз.")
        return
    period = f"за {days} днів" if days else "за весь час"
    chunks = split_text(f"🤖 <b>AI-аналіз журналу {period}</b>\n\n" + escape(text))
    await wait.edit_text(chunks[0])
    for c in chunks[1:]:
        await cb.message.answer(c)


@router.callback_query(F.data == "csv")
async def export_csv(cb: CallbackQuery, session: AsyncSession, user: User):
    if not user.can_manage:
        await cb.answer("Лише для керівників", show_alert=True)
        return
    reports = await repo.all_reports(session)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["№", "Дата", "Автор", "Деталь", "Тип дефекту (AI)", "Серйозність (AI)", "Що сталося",
                "Пропозиція автора", "Рекомендації AI", "Статус", "Рішення", "Хто закрив", "Дата закриття"])
    for r in reports:
        w.writerow([
            r.id, f"{r.created_at:%Y-%m-%d %H:%M}", r.author.title, r.part_name, r.ai_defect_type,
            SEVERITY_TITLES.get(r.ai_severity, r.ai_severity), r.description, r.proposal,
            "; ".join(r.ai_recommendations), STATUS_TITLES[r.status][2:], r.resolution,
            r.resolved_by.title if r.resolved_by else "",
            f"{r.resolved_at:%Y-%m-%d %H:%M}" if r.resolved_at else "",
        ])
    data = buf.getvalue().encode("utf-8-sig")
    await cb.message.answer_document(
        BufferedInputFile(data, filename=f"zhurnal_braku_{utcnow():%Y%m%d}.csv"),
        caption=f"Журнал: {len(reports)} звітів",
    )
    await cb.answer()
