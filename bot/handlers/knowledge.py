"""База знань: керування документами (адмін) і питання до неї (усі)."""
from __future__ import annotations

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from .. import kb as kb_store
from ..ai import AIUnavailable, Analyzer
from ..db import KnowledgeDoc, Role, User
from ..ui import BTN_ASK, BTN_KB, NOT_MENU, main_menu, short, split_text, step_kb

log = logging.getLogger(__name__)
router = Router(name="knowledge")

HISTORY_LEN = 6  # скільки попередніх реплік пам'ятати в діалозі


class KBUpload(StatesGroup):
    waiting = State()


class Ask(StatesGroup):
    chat = State()


# ---------- Керування (адмін) ----------

def _list_kb(docs: list[KnowledgeDoc]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="➕ Додати документ", callback_data="kb:add"))
    for d in docs:
        b.row(InlineKeyboardButton(text=f"📄 {short(d.title, 40)}", callback_data=f"kb:{d.id}"))
    return b.as_markup()


async def _list_text(session: AsyncSession, docs: list[KnowledgeDoc]) -> str:
    total = sum(len(d.text) for d in docs)
    text = f"📚 <b>База знань</b>: {len(docs)} док., {total:,} символів".replace(",", " ")
    if not docs:
        text += (
            "\n\nДодайте документи, щоб бот знав вашу компанію: орг. структуру, посадові інструкції, "
            "регламенти, технологічні карти. Бот використовує їх у відповідях на питання (❓ Запитати) "
            "та в рекомендаціях щодо браку."
        )
    return text


async def _deny(event) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer("Лише для адміністратора", show_alert=True)
    else:
        await event.answer("Лише для адміністратора")


@router.message(F.text == BTN_KB)
async def kb_menu(message: Message, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(message)
    docs = await kb_store.list_docs(session)
    await message.answer(await _list_text(session, docs), reply_markup=_list_kb(docs))


@router.callback_query(F.data == "kb:list")
async def kb_list_cb(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    docs = await kb_store.list_docs(session)
    await cb.message.edit_text(await _list_text(session, docs), reply_markup=_list_kb(docs))
    await cb.answer()


@router.callback_query(F.data == "kb:add")
async def kb_add(cb: CallbackQuery, state: FSMContext, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    await state.set_state(KBUpload.waiting)
    await cb.message.answer(
        f"Надішліть файл ({kb_store.SUPPORTED}) — можна кілька поспіль.\n"
        "Або напишіть текст повідомленням: перший рядок — назва, далі — зміст.\n\n"
        "Документ з такою ж назвою буде замінено новою версією.\n"
        "Скановані PDF (картинки без тексту) не підійдуть — потрібен текстовий файл.",
        reply_markup=step_kb(),
    )
    await cb.answer()


async def _store(message: Message, session: AsyncSession, user: User, title: str, text: str,
                 file_id: str | None) -> None:
    if not text.strip():
        await message.answer("⚠️ У документі не знайдено тексту (можливо, це скан). Документ не додано.")
        return
    title = short(title, 300)
    existing = next((d for d in await kb_store.list_docs(session) if d.title == title), None)
    other = await kb_store.total_chars(session, exclude_id=existing.id if existing else None)
    if other + len(text) > kb_store.KB_MAX_CHARS:
        await message.answer("⚠️ База знань переповнена. Видаліть зайві документи або скоротіть цей.")
        return
    doc, replaced = await kb_store.save_doc(session, user, title, text, file_id)
    await session.commit()
    verb = "оновлено" if replaced else "додано"
    await message.answer(
        f"✅ Документ «{escape(doc.title)}» {verb} ({len(text):,} символів).\n"
        "Надішліть ще файл або натисніть «Скасувати», щоб завершити.".replace(",", " ")
    )


@router.message(KBUpload.waiting, F.document)
async def kb_file(message: Message, session: AsyncSession, user: User, bot: Bot):
    doc = message.document
    filename = doc.file_name or "document"
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await message.answer("⚠️ Файл більший за 20 МБ — Telegram не дозволяє ботам його завантажити.")
        return
    try:
        data = (await bot.download(doc.file_id)).read()
        text = kb_store.extract_text(data, filename)
    except kb_store.UnsupportedFile as e:
        await message.answer(f"⚠️ {escape(str(e))}")
        return
    except Exception:
        log.exception("Не вдалося прочитати файл %s", filename)
        await message.answer("⚠️ Не вдалося прочитати файл. Перевірте, що він не пошкоджений і не захищений паролем.")
        return
    title = (message.caption or "").strip() or kb_store.title_from_filename(filename)
    await _store(message, session, user, title, text, doc.file_id)


@router.message(KBUpload.waiting, F.text, NOT_MENU)
async def kb_text(message: Message, session: AsyncSession, user: User):
    title, _, body = message.text.partition("\n")
    if not body.strip():
        await message.answer("Перший рядок — назва документа, з наступного рядка — зміст.")
        return
    await _store(message, session, user, title.strip(), body.strip(), None)


@router.callback_query(F.data.regexp(r"^kb:\d+$"))
async def kb_doc(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    doc = await session.get(KnowledgeDoc, int(cb.data.split(":")[1]))
    if doc is None:
        return await cb.answer("Не знайдено", show_alert=True)
    b = InlineKeyboardBuilder()
    if doc.file_id:
        b.row(InlineKeyboardButton(text="📥 Завантажити оригінал", callback_data=f"kbget:{doc.id}"))
    b.row(InlineKeyboardButton(text="🗑 Видалити", callback_data=f"kbdel:{doc.id}"))
    b.row(InlineKeyboardButton(text="⬅️ До списку", callback_data="kb:list"))
    preview = escape(short(doc.text, 700))
    await cb.message.edit_text(
        f"📄 <b>{escape(doc.title)}</b>\n{len(doc.text):,} символів · оновлено {doc.updated_at:%d.%m.%Y}\n\n"
        f"<i>{preview}</i>".replace(",", " "),
        reply_markup=b.as_markup(),
    )
    await cb.answer()


@router.callback_query(F.data.startswith("kbget:"))
async def kb_get(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    doc = await session.get(KnowledgeDoc, int(cb.data.split(":")[1]))
    if doc is None or not doc.file_id:
        return await cb.answer("Оригіналу немає", show_alert=True)
    await cb.message.answer_document(doc.file_id)
    await cb.answer()


@router.callback_query(F.data.startswith("kbdel:"))
async def kb_delete(cb: CallbackQuery, session: AsyncSession, user: User):
    if user.role != Role.admin:
        return await _deny(cb)
    parts = cb.data.split(":")
    doc = await session.get(KnowledgeDoc, int(parts[1]))
    if doc is None:
        return await cb.answer("Не знайдено", show_alert=True)
    if len(parts) == 2:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🗑 Так, видалити", callback_data=f"kbdel:{doc.id}:yes"),
            InlineKeyboardButton(text="Ні", callback_data=f"kb:{doc.id}"),
        ]])
        await cb.message.edit_text(f"Видалити «{escape(doc.title)}» з бази знань?", reply_markup=kb)
        return await cb.answer()
    await session.delete(doc)
    await session.commit()
    docs = await kb_store.list_docs(session)
    await cb.message.edit_text(await _list_text(session, docs), reply_markup=_list_kb(docs))
    await cb.answer("Видалено")


# ---------- Питання до бази знань (усі) ----------

@router.message(F.text == BTN_ASK)
async def ask_start(message: Message, state: FSMContext, session: AsyncSession, user: User):
    if not await kb_store.list_docs(session):
        await message.answer(
            "📚 База знань поки порожня. Адміністратор може додати документи в розділі «📚 База знань».",
            reply_markup=main_menu(user),
        )
        return
    await state.set_state(Ask.chat)
    await state.update_data(history=[])
    await message.answer(
        "❓ Поставте питання про орг. структуру, посадові інструкції чи процеси.\n"
        "Можна ставити уточнювальні питання. Щоб завершити — «Скасувати».",
        reply_markup=step_kb(),
    )


@router.message(Ask.chat, F.text, NOT_MENU)
async def ask_question(message: Message, state: FSMContext, session: AsyncSession, analyzer: Analyzer,
                       bot: Bot):
    question = message.text[:2000]
    history: list[dict] = (await state.get_data()).get("history", [])
    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        answer = await analyzer.ask(question, await kb_store.build_context(session), history)
    except AIUnavailable as e:
        await message.answer(f"⚠️ AI недоступний: {escape(str(e))}")
        return
    except Exception:
        log.exception("Помилка відповіді з бази знань")
        await message.answer("⚠️ Не вдалося отримати відповідь. Спробуйте ще раз.")
        return
    history = (history + [{"role": "user", "content": question}, {"role": "assistant", "content": answer}])
    await state.update_data(history=history[-HISTORY_LEN:])
    for chunk in split_text(escape(answer)):
        await message.answer(chunk)


@router.message(Ask.chat, NOT_MENU)
async def ask_not_text(message: Message):
    await message.answer("Напишіть питання текстом.")
