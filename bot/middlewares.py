"""Доступ: у кожен обробник передаються `user` (або відмова) та `session`."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import repo
from .db import Role


class DbAuthMiddleware(BaseMiddleware):
    def __init__(self, sessionmaker: async_sessionmaker, admin_ids: list[int]):
        self.sessionmaker = sessionmaker
        self.admin_ids = set(admin_ids)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return None
        async with self.sessionmaker() as session:
            user = await repo.get_user(session, tg_user.id)
            if tg_user.id in self.admin_ids and (user is None or user.role != Role.admin or not user.is_active):
                user = await repo.upsert_user(
                    session, tg_user.id, tg_user.full_name, tg_user.username, role=Role.admin
                )
                await session.commit()

            is_start = isinstance(event, Message) and (event.text or "").startswith("/start")
            if (user is None or not user.is_active) and not is_start:
                text = (
                    "⛔ У вас немає доступу до бота.\n"
                    f"Попросіть адміністратора додати вас. Ваш Telegram ID: <code>{tg_user.id}</code>"
                )
                if isinstance(event, Message):
                    await event.answer(text)
                elif isinstance(event, CallbackQuery):
                    await event.answer("Немає доступу", show_alert=True)
                return None

            data["session"] = session
            data["user"] = user
            result = await handler(event, data)
            await session.commit()
            return result
