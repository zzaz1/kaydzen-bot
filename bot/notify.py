from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from .db import User

log = logging.getLogger(__name__)


async def notify(bot: Bot, users: list[User], text: str, kb: InlineKeyboardMarkup | None = None,
                 exclude: int | None = None) -> None:
    for u in users:
        if u.id == exclude or not u.is_active:
            continue
        try:
            await bot.send_message(u.tg_id, text, reply_markup=kb)
        except Exception as e:  # користувач міг заблокувати бота
            log.warning("Не вдалося надіслати %s: %s", u.tg_id, e)
