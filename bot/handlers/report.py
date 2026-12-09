"""Створення звіту про брак: фото → AI-аналіз → опис → пропозиція → збереження."""
from __future__ import annotations

import logging
from dataclasses import asdict
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from .. import kb as kb_store
from .. import repo
from ..ai import AIUnavailable, Analyzer, DefectAnalysis
from ..config import Settings
from ..db import User
from ..notify import notify
from ..ui import (
    BTN_DONE_PHOTOS,
    BTN_NEW,
    BTN_SKIP,
    NOT_MENU,
    confirm_kb,
    format_analysis,
    main_menu,
    short,
    step_kb,
)

log = logging.getLogger(__name__)
router = Router(name="report")

MAX_PHOTOS = 10
MAX_TEXT = 1500
IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

# Фото збираються поза FSM: альбом приходить кількома апдейтами одночасно,
# і запис у стан FSM з паралельних обробників може загубити фото.
_pending: dict[int, list[str]] = {}
_seen_groups: dict[int, set[str]] = {}


def drop_pending(tg_id: int) -> None:
    _pending.pop(tg_id, None)
    _seen_groups.pop(tg_id, None)


class NewReport(StatesGroup):
    photos = State()
    part = State()
    description = State()
    proposal = State()
    confirm = State()


# Ідентифікатор файлу зберігаємо з префіксом: p: — фото, d: — зображення-документ
def encode_file(kind: str, file_id: str) -> str:
    return f"{kind}:{file_id}"


def decode_file(value: str) -> tuple[str, str]:
    kind, _, file_id = value.partition(":")
    return kind, file_id


@router.message(F.text == BTN_NEW)
async def new_report(message: Message, state: FSMContext):
    drop_pending(message.from_user.id)
    await state.clear()
    await state.set_state(NewReport.photos)
    await message.answer(
        "📷 Надішліть фото браку (можна кілька, до 10).\n"
        "Коли всі фото надіслані — натисніть «Фото готові». Якщо фото немає — «Пропустити».",
        reply_markup=step_kb(BTN_DONE_PHOTOS, BTN_SKIP),
    )


async def _add_file(message: Message, value: str):
    uid = message.from_user.id
    photos = _pending.setdefault(uid, [])
    if len(photos) >= MAX_PHOTOS:
        await message.answer(f"Максимум {MAX_PHOTOS} фото. Натисніть «Фото готові».")
        return
    photos.append(value)
    group = message.media_group_id
    if group:
        seen = _seen_groups.setdefault(uid, set())
        if group in seen:
            return
        seen.add(group)
        await message.answer("📎 Фото отримано. Надішліть ще або натисніть «Фото готові».")
    else:
        await message.answer(f"📎 Фото додано ({len(photos)}). Надішліть ще або натисніть «Фото готові».")


@router.message(NewReport.photos, F.photo)
async def got_photo(message: Message):
    await _add_file(message, encode_file("p", message.photo[-1].file_id))


@router.message(NewReport.photos, F.document)
async def got_doc(message: Message):
    if message.document.mime_type not in IMAGE_TYPES:
        await message.answer("Це не зображення. Надішліть фото (JPG/PNG).")
        return
    await _add_file(message, encode_file("d", message.document.file_id))


@router.message(NewReport.photos, F.text.in_({BTN_DONE_PHOTOS, BTN_SKIP}))
async def photos_done(message: Message, state: FSMContext):
    photos = list(_pending.get(message.from_user.id, [])) if message.text == BTN_DONE_PHOTOS else []
    if message.text == BTN_DONE_PHOTOS and not photos:
        await message.answer("Ви ще не надіслали жодного фото. Надішліть фото або натисніть «Пропустити».")
        return
    drop_pending(message.from_user.id)
    await state.update_data(photos=photos)
    await state.set_state(NewReport.part)
    await message.answer(
        "🔩 Вкажіть назву деталі / виробу, номер партії або дільницю (одним повідомленням).",
        reply_markup=step_kb(BTN_SKIP),
    )


@router.message(NewReport.photos, NOT_MENU)
async def photos_other(message: Message):
    await message.answer("Надішліть фото або натисніть «Фото готові» / «Пропустити».")


async def _download_images(bot: Bot, photos: list[str]) -> list[tuple[bytes, str]]:
    images = []
    for value in photos[:5]:
        kind, file_id = decode_file(value)
        buf = await bot.download(file_id)
        data = buf.read()
        media_type = "image/jpeg"
        if kind == "d":
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                media_type = "image/png"
            elif data[:4] == b"GIF8":
                media_type = "image/gif"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                media_type = "image/webp"
        images.append((data, media_type))
    return images


@router.message(NewReport.part, F.text, NOT_MENU)
async def got_part(message: Message, state: FSMContext, bot: Bot, analyzer: Analyzer,
                   session: AsyncSession, settings: Settings):
    part = "" if message.text == BTN_SKIP else short(message.text, 300)
    await state.update_data(part=part)
    data = await state.get_data()
    photos: list[str] = data.get("photos", [])

    analysis = DefectAnalysis()
    if photos:
        wait = await message.answer("🔎 Аналізую фото, це може зайняти до хвилини…")
        await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
        try:
            images = await _download_images(bot, photos)
            kb = await kb_store.build_context(session) if settings.kb_in_defect else ""
            analysis = await analyzer.analyze_defect(images, part_name=part, kb=kb)
            await wait.edit_text(format_analysis(analysis))
        except AIUnavailable as e:
            await wait.edit_text(f"⚠️ AI-аналіз недоступний: {escape(str(e))}\nПродовжуємо без нього.")
        except Exception:
            log.exception("Помилка аналізу фото")
            await wait.edit_text("⚠️ Не вдалося проаналізувати фото. Продовжуємо без аналізу.")
    await state.update_data(analysis=asdict(analysis))
    await state.set_state(NewReport.description)
    await message.answer(
        "✍️ Опишіть своїми словами, <b>що трапилось</b> з деталлю: коли помітили, на якій операції, "
        "скільки штук, можлива причина.",
        reply_markup=step_kb(),
    )


@router.message(NewReport.description, F.text, NOT_MENU)
async def got_description(message: Message, state: FSMContext):
    await state.update_data(description=message.text[:MAX_TEXT])
    await state.set_state(NewReport.proposal)
    await message.answer(
        "💡 Що <b>пропонуєте зробити</b>, щоб виправити (і щоб не повторилося)?",
        reply_markup=step_kb(BTN_SKIP),
    )


@router.message(NewReport.proposal, F.text, NOT_MENU)
async def got_proposal(message: Message, state: FSMContext):
    proposal = "" if message.text == BTN_SKIP else message.text[:MAX_TEXT]
    await state.update_data(proposal=proposal)
    await state.set_state(NewReport.confirm)
    d = await state.get_data()
    a = d.get("analysis") or {}
    preview = [
        "<b>Перевірте звіт:</b>",
        f"📷 Фото: {len(d.get('photos', []))}",
        f"🔩 Деталь: {escape(d.get('part') or '—')}",
    ]
    if a.get("defect_type"):
        preview.append(f"🤖 Дефект (AI): {escape(a['defect_type'])}")
    preview += [
        f"\n<b>Що сталося:</b>\n{escape(d.get('description', ''))}",
        f"\n<b>Пропозиція:</b>\n{escape(proposal or '—')}",
    ]
    await message.answer("\n".join(preview), reply_markup=confirm_kb())


@router.message(NewReport.part, NOT_MENU)
@router.message(NewReport.description, NOT_MENU)
@router.message(NewReport.proposal, NOT_MENU)
async def need_text(message: Message):
    await message.answer("Будь ласка, надішліть текстове повідомлення.")


@router.callback_query(NewReport.confirm, F.data == "rep:save")
async def save(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User, bot: Bot):
    d = await state.get_data()
    a = d.get("analysis") or {}
    report = await repo.create_report(
        session,
        user,
        part_name=d.get("part", ""),
        photo_ids=d.get("photos", []),
        ai_summary=a.get("summary", ""),
        ai_defect_type=a.get("defect_type", ""),
        ai_severity=a.get("severity", ""),
        ai_causes=a.get("probable_causes", []),
        ai_recommendations=a.get("recommendations", [])
        + ([f"Відповідальний / кого повідомити: {a['responsible']}"] if a.get("responsible") else []),
        description=d.get("description", ""),
        proposal=d.get("proposal", ""),
    )
    await session.commit()
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(f"✅ Звіт <b>#{report.id}</b> збережено в журналі. Дякую!", reply_markup=main_menu(user))
    await cb.answer()

    managers = await repo.list_managers(session)
    sev = {"critical": "🚨 ", "high": "⚠️ "}.get(report.ai_severity, "")
    text = (
        f"{sev}<b>Новий звіт про брак #{report.id}</b>\n"
        f"👤 {escape(user.title)}\n🔩 {escape(report.part_name or '—')}\n"
        f"{escape(short(report.description, 300))}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Відкрити звіт", callback_data=f"r:{report.id}:active:0")]]
    )
    await notify(bot, managers, text, kb, exclude=user.id)


@router.callback_query(F.data == "rep:cancel")
async def cancel_report(cb: CallbackQuery, state: FSMContext, user: User):
    await state.clear()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer("Звіт скасовано.", reply_markup=main_menu(user))
    await cb.answer()
