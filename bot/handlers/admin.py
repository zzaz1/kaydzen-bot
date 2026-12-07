"""Адмінка: користувачі, ролі, запрошення."""
from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from .. import repo
from ..db import ROLE_TITLES, Role, User
from ..ui import BTN_USERS, role_kb

router = Router(name="admin")

ROLE_ICONS = {Role.admin: "👑", Role.manager: "🛠", Role.worker: "👷"}


def _users_kb(users: list[User]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="➕ Запросити користувача", callback_data="inv:new"))
    for u in users:
        mark = ROLE_ICONS[u.role] if u.is_active else "🚫"
        b.row(InlineKeyboardButton(text=f"{mark} {u.title}", callback_data=f"u:{u.id}"))
    return b.as_markup()


def _user_card(u: User, me: User) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"<b>{escape(u.title)}</b>\n"
        f"Username: {('@' + escape(u.username)) if u.username else '—'}\n"
        f"Telegram ID: <code>{u.tg_id}</code>\n"
        f"Роль: <b>{ROLE_TITLES[u.role]}</b>\n"
        f"Статус: {'активний' if u.is_active else '🚫 заблокований'}\n"
        f"Додано: {u.created_at:%d.%m.%Y}"
    )
    b = InlineKeyboardBuilder()
    if u.id != me.id:
        b.row(*[
            InlineKeyboardButton(text=("• " if r == u.role else "") + ROLE_TITLES[r], callback_data=f"ur:{u.id}:{r.value}")
            for r in Role
        ], width=1)
        b.row(InlineKeyboardButton(
            text="🚫 Заблокувати" if u.is_active else "✅ Розблокувати", callback_data=f"ua:{u.id}"
        ))
    b.row(InlineKeyboardButton(text="⬅️ До списку", callback_data="users"))
    return text, b.as_markup()


async def _deny(event) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer("Лише для адміністратора", show_alert=True)
    else:
        await event.answer("Лише для адміністратора")


@router.message(F.text == BTN_USERS)
async def users(message: Message, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(message)
    await message.answer("👥 <b>Користувачі</b>", reply_markup=_users_kb(await repo.list_users(session)))


@router.callback_query(F.data == "users")
async def users_cb(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    await cb.message.edit_text("👥 <b>Користувачі</b>", reply_markup=_users_kb(await repo.list_users(session)))
    await cb.answer()


@router.callback_query(F.data.startswith("u:"))
async def user_card(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    target = await repo.get_user_by_id(session, int(cb.data.split(":")[1]))
    if target is None:
        return await cb.answer("Не знайдено", show_alert=True)
    text, kb = _user_card(target, user)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()


@router.callback_query(F.data.startswith("ur:"))
async def set_role(cb: CallbackQuery, session: AsyncSession, user: User, bot: Bot):
    if user.role != Role.admin:
        return await _deny(cb)
    _, uid, role = cb.data.split(":")
    target = await repo.get_user_by_id(session, int(uid))
    if target is None or target.id == user.id:
        return await cb.answer("Неможливо", show_alert=True)
    target.role = Role(role)
    await session.commit()
    text, kb = _user_card(target, user)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer("Роль змінено")
    try:
        await bot.send_message(target.tg_id, f"Вашу роль змінено на <b>{ROLE_TITLES[target.role]}</b>. Натисніть /start")
    except Exception:
        pass


@router.callback_query(F.data.startswith("ua:"))
async def toggle_active(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    target = await repo.get_user_by_id(session, int(cb.data.split(":")[1]))
    if target is None or target.id == user.id:
        return await cb.answer("Неможливо", show_alert=True)
    target.is_active = not target.is_active
    await session.commit()
    text, kb = _user_card(target, user)
    await cb.message.edit_text(text, reply_markup=kb)
    await cb.answer()


@router.callback_query(F.data == "inv:new")
async def invite_role(cb: CallbackQuery, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    await cb.message.answer("Оберіть роль для нового користувача:", reply_markup=role_kb("inv"))
    await cb.answer()


@router.callback_query(F.data.startswith("inv:"))
async def invite_create(cb: CallbackQuery, session: AsyncSession, user: User, bot: Bot):
    if user.role != Role.admin:
        return await _deny(cb)
    role = Role(cb.data.split(":")[1])
    inv = await repo.create_invite(session, role, user)
    await session.commit()
    me = await bot.me()
    link = f"https://t.me/{me.username}?start=inv_{inv.code}"
    await cb.message.edit_text(
        f"🔗 Запрошення ({ROLE_TITLES[role]}), одноразове:\n\n<code>{link}</code>\n\n"
        "Перешліть посилання працівнику — після переходу він отримає доступ."
    )
    await cb.answer()


@router.message(Command("adduser"))
async def add_user(message: Message, command: CommandObject, session: AsyncSession, user: User):
    """/adduser <telegram_id> <admin|manager|worker> [Ім'я Прізвище]"""
    if user.role != Role.admin:
        return await _deny(message)
    parts = (command.args or "").split(maxsplit=2)
    try:
        tg_id, role = int(parts[0]), Role(parts[1])
    except (IndexError, ValueError):
        await message.answer(
            "Формат: <code>/adduser 123456789 worker Іван Петренко</code>\nРолі: admin, manager, worker"
        )
        return
    name = parts[2] if len(parts) > 2 else ""
    target = await repo.upsert_user(session, tg_id, name, None, role=role)
    if name:
        target.full_name = name
    await session.commit()
    await message.answer(
        f"✅ Додано: {escape(target.title)} — {ROLE_TITLES[role]}.\nНехай відкриє бота і натисне /start."
    )
