"""Клавіатури та форматування повідомлень."""
from __future__ import annotations

from html import escape

from aiogram import F
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .ai import DefectAnalysis
from .db import ROLE_TITLES, SEVERITY_TITLES, STATUS_TITLES, Report, Role, Status, User
from .repo import PAGE_SIZE

BTN_NEW = "➕ Повідомити про брак"
BTN_JOURNAL = "📋 Журнал"
BTN_MINE = "🗂 Мої звіти"
BTN_STATS = "📊 Аналітика"
BTN_USERS = "👥 Користувачі"
BTN_ASK = "❓ Запитати"
BTN_KB = "📚 База знань"
BTN_CANCEL = "✖️ Скасувати"
BTN_SKIP = "⏭ Пропустити"
BTN_DONE_PHOTOS = "✅ Фото готові"

MAX_MSG = 4000

# Кнопки головного меню: натискання завжди перериває поточну дію
MENU_TEXTS = {BTN_NEW, BTN_ASK, BTN_JOURNAL, BTN_MINE, BTN_STATS, BTN_USERS, BTN_KB}
NOT_MENU = ~F.text.in_(MENU_TEXTS)


def main_menu(user: User) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_NEW), KeyboardButton(text=BTN_ASK)],
        [KeyboardButton(text=BTN_JOURNAL), KeyboardButton(text=BTN_MINE)],
    ]
    if user.can_manage:
        rows.append([KeyboardButton(text=BTN_STATS)])
    if user.role == Role.admin:
        rows[-1].append(KeyboardButton(text=BTN_USERS))
        rows.append([KeyboardButton(text=BTN_KB)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def step_kb(*buttons: str) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=b)] for b in buttons]
    rows.append([KeyboardButton(text=BTN_CANCEL)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Надіслати", callback_data="rep:save"),
                InlineKeyboardButton(text="✖️ Скасувати", callback_data="rep:cancel"),
            ]
        ]
    )


FILTERS = [
    ("active", "Активні"),
    ("open", "Відкриті"),
    ("in_progress", "В роботі"),
    ("done", "Виконані"),
    ("all", "Всі"),
]


def journal_kb(reports: list[Report], total: int, flt: str, page: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for r in reports:
        b.row(
            InlineKeyboardButton(
                text=f"#{r.id} {STATUS_TITLES[r.status][:1]} {short(r.part_name or r.ai_defect_type or 'Без назви', 30)}"
                f" · {r.created_at:%d.%m}",
                callback_data=f"r:{r.id}:{flt}:{page}",
            )
        )
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"j:{flt}:{page - 1}"))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"j:{flt}:{page + 1}"))
    b.row(*nav)
    if flt != "mine":
        b.row(
            *[
                InlineKeyboardButton(text=("• " if k == flt else "") + t, callback_data=f"j:{k}:0")
                for k, t in FILTERS[:3]
            ]
        )
        b.row(
            *[
                InlineKeyboardButton(text=("• " if k == flt else "") + t, callback_data=f"j:{k}:0")
                for k, t in FILTERS[3:]
            ]
        )
    return b.as_markup()


def report_kb(r: Report, user: User, flt: str, page: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if r.photo_ids:
        b.row(InlineKeyboardButton(text=f"📷 Фото ({len(r.photo_ids)})", callback_data=f"ph:{r.id}"))
    if user.can_manage:
        row = []
        if r.status != Status.in_progress:
            row.append(InlineKeyboardButton(text="🛠 В роботу", callback_data=f"st:{r.id}:in_progress"))
        if r.status != Status.done:
            row.append(InlineKeyboardButton(text="✅ Виконано", callback_data=f"st:{r.id}:done"))
        if r.status != Status.rejected:
            row.append(InlineKeyboardButton(text="❌ Відхилити", callback_data=f"st:{r.id}:rejected"))
        if r.status in (Status.done, Status.rejected):
            row.append(InlineKeyboardButton(text="↩️ Відкрити знову", callback_data=f"st:{r.id}:open"))
        b.row(*row[:2])
        if row[2:]:
            b.row(*row[2:])
    b.row(InlineKeyboardButton(text="💬 Коментар", callback_data=f"cm:{r.id}"))
    b.row(InlineKeyboardButton(text="⬅️ До журналу", callback_data=f"j:{flt}:{page}"))
    return b.as_markup()


def short(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def bullets(items: list[str]) -> str:
    return "\n".join(f"• {escape(i)}" for i in items)


def format_analysis(a: DefectAnalysis) -> str:
    parts = [f"🤖 <b>AI-аналіз фото</b>\n{escape(a.summary)}"]
    if a.defect_type:
        parts.append(f"<b>Тип дефекту:</b> {escape(a.defect_type)}")
    if a.severity:
        parts.append(f"<b>Серйозність:</b> {SEVERITY_TITLES.get(a.severity, a.severity)}")
    if a.probable_causes:
        parts.append("<b>Ймовірні причини:</b>\n" + bullets(a.probable_causes))
    if a.recommendations:
        parts.append("<b>Як виправити:</b>\n" + bullets(a.recommendations))
    if a.responsible:
        parts.append(f"<b>Відповідальний / кого повідомити:</b> {escape(a.responsible)}")
    if a.missing_info:
        parts.append(f"<i>Для точнішого висновку: {escape(a.missing_info)}</i>")
    return "\n\n".join(parts)


def format_report(r: Report, full: bool = True) -> str:
    lines = [
        f"<b>Звіт #{r.id}</b> — {STATUS_TITLES[r.status]}",
        f"📅 {r.created_at:%d.%m.%Y %H:%M} UTC · 👤 {escape(r.author.title)}",
    ]
    if r.part_name:
        lines.append(f"🔩 <b>Деталь:</b> {escape(r.part_name)}")
    if r.ai_defect_type or r.ai_severity:
        sev = SEVERITY_TITLES.get(r.ai_severity, r.ai_severity)
        lines.append(f"⚠️ <b>Дефект:</b> {escape(r.ai_defect_type or '—')} (серйозність: {sev or '—'})")
    if r.description:
        lines.append(f"\n<b>Що сталося (автор):</b>\n{escape(r.description)}")
    if r.proposal:
        lines.append(f"\n<b>Пропозиція автора:</b>\n{escape(r.proposal)}")
    if full and (r.ai_summary or r.ai_recommendations):
        lines.append(f"\n🤖 <b>AI:</b> {escape(r.ai_summary)}")
        if r.ai_causes:
            lines.append("<b>Причини:</b>\n" + bullets(r.ai_causes))
        if r.ai_recommendations:
            lines.append("<b>Рекомендації:</b>\n" + bullets(r.ai_recommendations))
    if r.resolution:
        who = f" ({escape(r.resolved_by.title)})" if r.resolved_by else ""
        lines.append(f"\n✅ <b>Рішення{who}:</b>\n{escape(r.resolution)}")
    if full:
        history = [e for e in r.events if e.action != "created"]
        if history:
            lines.append("\n<b>Історія:</b>")
            for e in history[-10:]:
                what = STATUS_TITLES[e.status] if e.action == "status" and e.status else "💬"
                txt = f" — {escape(short(e.comment, 200))}" if e.comment else ""
                lines.append(f"{e.created_at:%d.%m %H:%M} {escape(e.user.title)}: {what}{txt}")
    text = "\n".join(lines)
    if len(text) > MAX_MSG and full:
        return format_report(r, full=False)
    return text


def split_text(text: str, n: int = MAX_MSG) -> list[str]:
    chunks, cur = [], ""
    for para in text.split("\n"):
        while len(para) > n:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(para[:n])
            para = para[n:]
        if len(cur) + len(para) + 1 > n:
            chunks.append(cur)
            cur = para
        else:
            cur = f"{cur}\n{para}" if cur else para
    if cur:
        chunks.append(cur)
    return chunks


def role_kb(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=title, callback_data=f"{prefix}:{role.value}")]
            for role, title in ROLE_TITLES.items()
        ]
    )
