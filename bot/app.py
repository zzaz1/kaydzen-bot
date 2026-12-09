from aiogram import Dispatcher
from sqlalchemy.ext.asyncio import async_sessionmaker

from .ai import Analyzer
from .config import Settings
from .handlers import admin, common, journal, knowledge, report, stats
from .middlewares import DbAuthMiddleware


def build_dispatcher(settings: Settings, analyzer: Analyzer, sessionmaker: async_sessionmaker) -> Dispatcher:
    dp = Dispatcher(settings=settings, analyzer=analyzer)
    auth = DbAuthMiddleware(sessionmaker, settings.admin_ids)
    dp.message.outer_middleware(auth)
    dp.callback_query.outer_middleware(auth)
    # common першим: /cancel і «Скасувати» мають спрацьовувати з будь-якого кроку
    dp.include_routers(common.router, report.router, journal.router, admin.router, stats.router, knowledge.router)
    return dp
