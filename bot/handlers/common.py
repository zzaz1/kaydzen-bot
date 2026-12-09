from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from .. import repo
from ..db import ROLE_TITLES, User
from ..ui import BTN_CANCEL, MENU_TEXTS, main_menu

router = Router(name="common")

HELP = """<b>Як користуватися ботом</b>

➕ <b>Повідомити про брак</b> — надішліть фото, бот проаналізує, що на ньому, і підкаже, як виправити.
Потім опишіть, що трапилось, і запропонуйте рішення. Звіт потрапить у спільний журнал, керівники отримають сповіщення.

❓ <b>Запитати</b> — питання про орг. структуру, посадові інструкції, процеси (відповідь з бази знань).

📋 <b>Журнал</b> — усі звіти з фільтрами (активні, відкриті, в роботі, виконані).
🗂 <b>Мої звіти</b> — лише ваші звіти.
📊 <b>Аналітика</b> (керівники) — статистика, прострочені звіти, AI-аналіз журналу, експорт у CSV.
👥 <b>Користувачі</b> (адміністратор) — запрошення, ролі, блокування.
📚 <b>База знань</b> (адміністратор) — завантаження документів: PDF, DOCX, TXT.

/cancel — скасувати поточну дію
/myid — ваш Telegram ID"""


@router.message(CommandStart())
async def start(message: Message, command: CommandObject, session: AsyncSession, user: User | None,
                state: FSMContext):
    await state.clear()
    tg = message.from_user
    arg = command.args or ""
    if arg.startswith("inv_"):
        new_user = await repo.use_invite(session, arg[4:], tg.id, tg.full_name, tg.username)
        if new_user is None:
            if user is None or not user.is_active:
                await message.answer("⛔ Запрошення недійсне або вже використане. Зверніться до адміністратора.")
                return
        else:
            user = new_user
            await message.answer(f"✅ Вас додано з роллю: <b>{ROLE_TITLES[user.role]}</b>")
    if user is None or not user.is_active:
        await message.answer(
            "⛔ У вас немає доступу до бота.\n"
            f"Попросіть адміністратора надіслати вам запрошення. Ваш Telegram ID: <code>{tg.id}</code>"
        )
        return
    await message.answer(
        f"Вітаю, {user.title}! Роль: <b>{ROLE_TITLES[user.role]}</b>\n\nОберіть дію в меню 👇 (/help — довідка)",
        reply_markup=main_menu(user),
    )


@router.message(Command("help"))
async def help_cmd(message: Message, user: User):
    await message.answer(HELP, reply_markup=main_menu(user))


@router.message(Command("myid"))
async def myid(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cancel(message: Message, state: FSMContext, user: User):
    from .report import drop_pending

    drop_pending(message.from_user.id)
    await state.clear()
    await message.answer("Скасовано.", reply_markup=main_menu(user))


@router.message(F.text.in_(MENU_TEXTS), ~StateFilter(None))
async def menu_interrupts(message: Message, state: FSMContext):
    """Кнопка меню посеред іншої дії: скидаємо дію і передаємо далі відповідному обробнику."""
    from .report import drop_pending

    drop_pending(message.from_user.id)
    await state.clear()
    raise SkipHandler


@router.callback_query(F.data == "noop")
async def noop(cb: CallbackQuery):
    await cb.answer()
