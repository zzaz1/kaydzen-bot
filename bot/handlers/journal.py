"""Спільний журнал: перегляд, фото, зміна статусу, коментарі."""
from __future__ import annotations

from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InputMediaDocument, InputMediaPhoto, Message
from sqlalchemy.ext.asyncio import AsyncSession

from .. import repo
from ..db import STATUS_TITLES, Status, User
from ..notify import notify
from ..ui import BTN_JOURNAL, BTN_MINE, BTN_SKIP, NOT_MENU, format_report, journal_kb, main_menu, report_kb, step_kb
from .report import decode_file

router = Router(name="journal")

FILTER_TITLES = {
    "active": "активні", "open": "відкриті", "in_progress": "в роботі",
    "done": "виконані", "rejected": "відхилені", "all": "всі", "mine": "мої",
}


class Resolve(StatesGroup):
    comment = State()


class Comment(StatesGroup):
    text = State()


async def _journal_view(session: AsyncSession, user: User, flt: str, page: int):
    reports, total = await repo.list_reports(session, user, flt, page)
    title = f"📋 <b>Журнал</b> ({FILTER_TITLES.get(flt, flt)}): {total}"
    if not total:
        title += "\n\nЗвітів немає."
    return title, journal_kb(reports, total, flt, page)


@router.message(F.text == BTN_JOURNAL)
async def journal(message: Message, session: AsyncSession, user: User):
    text, kb = await _journal_view(session, user, "active", 0)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == BTN_MINE)
async def mine(message: Message, session: AsyncSession, user: User):
    text, kb = await _journal_view(session, user, "mine", 0)
    await message.answer(text, reply_markup=kb)


async def _edit(cb: CallbackQuery, text: str, kb) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await cb.message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("j:"))
async def journal_page(cb: CallbackQuery, session: AsyncSession, user: User):
    _, flt, page = cb.data.split(":")
    text, kb = await _journal_view(session, user, flt, int(page))
    await _edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data.startswith("r:"))
async def open_report(cb: CallbackQuery, session: AsyncSession, user: User):
    _, rid, flt, page = cb.data.split(":")
    report = await repo.get_report(session, int(rid))
    if report is None:
        await cb.answer("Звіт не знайдено", show_alert=True)
        return
    await _edit(cb, format_report(report), report_kb(report, user, flt, int(page)))
    await cb.answer()


@router.callback_query(F.data.startswith("ph:"))
async def photos(cb: CallbackQuery, session: AsyncSession, bot: Bot):
    report = await repo.get_report(session, int(cb.data.split(":")[1]))
    if report is None or not report.photo_ids:
        await cb.answer("Фото немає", show_alert=True)
        return
    await cb.answer()
    photos, docs = [], []
    for value in report.photo_ids:
        kind, file_id = decode_file(value)
        (docs if kind == "d" else photos).append(file_id)
    caption = f"Фото до звіту #{report.id}"
    if photos:
        media = [InputMediaPhoto(media=f) for f in photos]
        media[0].caption = caption
        await bot.send_media_group(cb.message.chat.id, media)
    if docs:
        media = [InputMediaDocument(media=f) for f in docs]
        media[-1].caption = caption
        await bot.send_media_group(cb.message.chat.id, media)


async def _apply_status(session: AsyncSession, bot: Bot, report, user: User, status: Status, comment: str = ""):
    await repo.set_status(session, report, user, status, comment)
    await session.commit()
    await session.refresh(report)
    text = f"Звіт <b>#{report.id}</b>: статус змінено на {STATUS_TITLES[status]} ({escape(user.title)})"
    if comment:
        text += f"\n💬 {escape(comment)}"
    await notify(bot, [report.author], text, exclude=user.id)


@router.callback_query(F.data.startswith("st:"))
async def change_status(cb: CallbackQuery, session: AsyncSession, user: User, bot: Bot, state: FSMContext):
    if not user.can_manage:
        await cb.answer("Змінювати статус можуть лише керівники", show_alert=True)
        return
    _, rid, status = cb.data.split(":")
    report = await repo.get_report(session, int(rid))
    if report is None:
        await cb.answer("Звіт не знайдено", show_alert=True)
        return
    status = Status(status)
    if status in (Status.done, Status.rejected):
        await state.set_state(Resolve.comment)
        await state.update_data(report_id=report.id, status=status.value)
        prompt = "Що було зроблено? Опишіть рішення" if status == Status.done else "Вкажіть причину відхилення"
        await cb.message.answer(f"{prompt} для звіту #{report.id}:", reply_markup=step_kb(BTN_SKIP))
        await cb.answer()
        return
    await _apply_status(session, bot, report, user, status)
    await _edit(cb, format_report(report), report_kb(report, user, "active", 0))
    await cb.answer(STATUS_TITLES[status])


@router.message(Resolve.comment, F.text, NOT_MENU)
async def resolve_comment(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot):
    d = await state.get_data()
    await state.clear()
    report = await repo.get_report(session, d["report_id"])
    if report is None:
        await message.answer("Звіт не знайдено.", reply_markup=main_menu(user))
        return
    comment = "" if message.text == BTN_SKIP else message.text[:1500]
    await _apply_status(session, bot, report, user, Status(d["status"]), comment)
    await message.answer("Збережено.", reply_markup=main_menu(user))
    await message.answer(format_report(report), reply_markup=report_kb(report, user, "active", 0))


@router.callback_query(F.data.startswith("cm:"))
async def comment_start(cb: CallbackQuery, state: FSMContext):
    rid = int(cb.data.split(":")[1])
    await state.set_state(Comment.text)
    await state.update_data(report_id=rid)
    await cb.message.answer(f"Напишіть коментар до звіту #{rid}:", reply_markup=step_kb())
    await cb.answer()


@router.message(Comment.text, F.text, NOT_MENU)
async def comment_save(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot):
    d = await state.get_data()
    await state.clear()
    report = await repo.get_report(session, d["report_id"])
    if report is None:
        await message.answer("Звіт не знайдено.", reply_markup=main_menu(user))
        return
    await repo.add_comment(session, report, user, message.text[:1500])
    await session.commit()
    await session.refresh(report)
    await message.answer("💬 Коментар додано.", reply_markup=main_menu(user))
    await message.answer(format_report(report), reply_markup=report_kb(report, user, "active", 0))
    text = f"💬 Новий коментар до звіту <b>#{report.id}</b> від {escape(user.title)}:\n{escape(message.text[:500])}"
    await notify(bot, [report.author], text, exclude=user.id)
