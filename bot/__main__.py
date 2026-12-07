"""Запуск: python -m bot"""
import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from .ai import Analyzer
from .config import get_settings
from .db import init_db, make_engine
from .app import build_dispatcher


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    sessionmaker = await init_db(make_engine(settings.database_url))

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    analyzer = Analyzer(settings.claude_model, settings.anthropic_api_key)
    dp = build_dispatcher(settings, analyzer, sessionmaker)

    await bot.set_my_commands([
        BotCommand(command="start", description="Головне меню"),
        BotCommand(command="help", description="Довідка"),
        BotCommand(command="cancel", description="Скасувати дію"),
        BotCommand(command="myid", description="Мій Telegram ID"),
    ])
    logging.info("Бот запущено")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
