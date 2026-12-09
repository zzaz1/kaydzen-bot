"""Наскрізний сценарій на імітованому Telegram API (без мережі)."""
import re
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import EditMessageText, GetMe, SendDocument, SendMessage, TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User as TgUser

from bot import repo
from bot.ai import DefectAnalysis
from bot.app import build_dispatcher
from bot.config import Settings
from bot.db import Status, init_db, make_engine
from bot.handlers import report as report_handlers
from bot.ui import BTN_DONE_PHOTOS, BTN_NEW, BTN_STATS

ADMIN, WORKER, STRANGER = 1, 2, 3


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self._mid = 1000

    async def close(self):
        pass

    async def stream_content(self, *a, **kw):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return TgUser(id=999, is_bot=True, first_name="Bot", username="test_bot")
        if isinstance(method, (SendMessage, EditMessageText, SendDocument)):
            self._mid += 1
            chat_id = getattr(method, "chat_id", None) or ADMIN
            return Message(
                message_id=self._mid, date=datetime.now(), chat=Chat(id=chat_id, type="private"),
                text=getattr(method, "text", None),
            ).as_(bot)
        return True

    def sent(self, chat_id=None):
        return [c for c in self.calls if isinstance(c, (SendMessage, EditMessageText))
                and (chat_id is None or c.chat_id == chat_id)]


class FakeAnalyzer:
    def __init__(self):
        self.kb_seen: list[str] = []
        self.questions: list[tuple[str, list]] = []

    async def analyze_defect(self, images, part_name="", note="", kb=""):
        assert images and part_name == "Вал 20 мм"
        self.kb_seen.append(kb)
        return DefectAnalysis(summary="Тріщина біля шпонкового пазу", defect_type="Тріщина",
                              severity="high", probable_causes=["перегрів"],
                              recommendations=["перевірити режим термообробки"])

    async def analyze_journal(self, reports):
        return "Все добре"

    async def ask(self, question, kb, history=None):
        self.kb_seen.append(kb)
        self.questions.append((question, list(history or [])))
        return "Відповідає начальник цеху. Джерело: Орг структура"


@pytest.fixture
async def env(monkeypatch):
    sm = await init_db(make_engine("sqlite+aiosqlite:///:memory:"))
    settings = Settings(bot_token="123:TEST", admin_ids=[ADMIN])
    analyzer = FakeAnalyzer()
    dp = build_dispatcher(settings, analyzer, sm)
    session = FakeSession()
    bot = Bot("123:TEST", session=session)
    bot.analyzer = analyzer  # для перевірок у тестах

    async def fake_download(bot, photos):
        return [(b"img", "image/jpeg") for _ in photos]

    monkeypatch.setattr(report_handlers, "_download_images", fake_download)
    yield dp, bot, session, sm
    # роутери — глобальні об'єкти модулів; від'єднуємо, щоб наступний тест зібрав новий диспетчер
    for r in dp.sub_routers:
        r._parent_router = None


_uid = 0


def _user(tg_id):
    return TgUser(id=tg_id, is_bot=False, first_name=f"U{tg_id}")


def _msg(tg_id, text=None, photo=False):
    global _uid
    _uid += 1
    kw = {}
    if photo:
        kw["photo"] = [PhotoSize(file_id=f"ph{_uid}", file_unique_id=f"u{_uid}", width=100, height=100)]
    return Update(update_id=_uid, message=Message(
        message_id=_uid, date=datetime.now(), chat=Chat(id=tg_id, type="private"),
        from_user=_user(tg_id), text=text, **kw))


def _cb(tg_id, data):
    global _uid
    _uid += 1
    msg = Message(message_id=_uid, date=datetime.now(), chat=Chat(id=tg_id, type="private"), text="x")
    return Update(update_id=_uid, callback_query=CallbackQuery(
        id=str(_uid), from_user=_user(tg_id), chat_instance="c", data=data, message=msg))


async def test_full_flow(env):
    dp, bot, tg, sm = env
    feed = lambda u: dp.feed_update(bot, u)  # noqa: E731

    # Сторонній не має доступу
    await feed(_msg(STRANGER, "привіт"))
    assert "немає доступу" in tg.sent(STRANGER)[-1].text

    # Адмін створює запрошення для працівника
    await feed(_msg(ADMIN, "/start"))
    await feed(_cb(ADMIN, "inv:new"))
    await feed(_cb(ADMIN, "inv:worker"))
    link = tg.sent(ADMIN)[-1].text
    code = re.search(r"start=(inv_[\w-]+)", link).group(1)

    # Працівник приєднується
    await feed(_msg(WORKER, f"/start {code}"))
    assert any("Працівник" in m.text for m in tg.sent(WORKER))

    # Працівник створює звіт
    await feed(_msg(WORKER, BTN_NEW))
    await feed(_msg(WORKER, photo=True))
    await feed(_msg(WORKER, photo=True))
    await feed(_msg(WORKER, BTN_DONE_PHOTOS))
    await feed(_msg(WORKER, "Вал 20 мм"))
    assert any("Тріщина біля шпонкового" in (m.text or "") for m in tg.sent(WORKER))
    await feed(_msg(WORKER, "Помітили після токарної операції, 3 шт."))
    await feed(_msg(WORKER, "Знизити оберти, перевірити різець"))
    await feed(_cb(WORKER, "rep:save"))
    assert any("Звіт <b>#1</b> збережено" in (m.text or "") for m in tg.sent(WORKER))
    assert any("Новий звіт про брак #1" in (m.text or "") for m in tg.sent(ADMIN))

    async with sm() as s:
        r = await repo.get_report(s, 1)
        assert r.part_name == "Вал 20 мм" and len(r.photo_ids) == 2
        assert r.ai_defect_type == "Тріщина" and r.ai_severity == "high"
        assert r.proposal.startswith("Знизити")

    # Працівник не може змінити статус
    await feed(_cb(WORKER, "st:1:done"))

    # Адмін закриває звіт з рішенням
    await feed(_cb(ADMIN, "r:1:active:0"))
    await feed(_cb(ADMIN, "st:1:done"))
    await feed(_msg(ADMIN, "Замінили різець, партію перебрали"))
    assert any("Виконано" in (m.text or "") for m in tg.sent(WORKER))

    async with sm() as s:
        r = await repo.get_report(s, 1)
        assert r.status == Status.done and r.resolution.startswith("Замінили")

    # Аналітика та експорт
    await feed(_msg(ADMIN, BTN_STATS))
    assert "Всього звітів: <b>1</b>" in tg.sent(ADMIN)[-1].text
    await feed(_cb(ADMIN, "csv"))
    assert any(isinstance(c, SendDocument) for c in tg.calls)
    await feed(_cb(ADMIN, "ai:30"))
    assert "Все добре" in tg.sent(ADMIN)[-1].text

    # Працівник не бачить аналітику
    await feed(_msg(WORKER, BTN_STATS))
    assert "керівникам" in tg.sent(WORKER)[-1].text


def _doc_msg(tg_id, filename, file_id):
    global _uid
    _uid += 1
    from aiogram.types import Document
    return Update(update_id=_uid, message=Message(
        message_id=_uid, date=datetime.now(), chat=Chat(id=tg_id, type="private"), from_user=_user(tg_id),
        document=Document(file_id=file_id, file_unique_id=file_id, file_name=filename, file_size=1000)))


async def test_knowledge_base(env):
    import io

    import docx

    from bot.ui import BTN_ASK, BTN_JOURNAL, BTN_KB

    dp, bot, tg, sm = env
    feed = lambda u: dp.feed_update(bot, u)  # noqa: E731
    d = docx.Document()
    d.add_paragraph("Начальник цеху: Коваль Петро. Відповідає за якість на дільниці токарної обробки.")
    buf = io.BytesIO()
    d.save(buf)
    files = {"f1": buf.getvalue()}

    async def fake_download(file_id, *a, **kw):
        return io.BytesIO(files[file_id])

    bot.download = fake_download

    # Порожня база: питання не приймаються
    await feed(_msg(ADMIN, "/start"))
    await feed(_msg(ADMIN, BTN_ASK))
    assert "порожня" in tg.sent(ADMIN)[-1].text

    # Адмін додає документ
    await feed(_msg(ADMIN, BTN_KB))
    await feed(_cb(ADMIN, "kb:add"))
    await feed(_doc_msg(ADMIN, "Орг_структура.docx", "f1"))
    assert "«Орг структура» додано" in tg.sent(ADMIN)[-1].text
    # Текстом
    await feed(_msg(ADMIN, "Регламент браку\nПро брак повідомляти майстра зміни протягом години."))
    assert "«Регламент браку» додано" in tg.sent(ADMIN)[-1].text

    # Кнопка меню перериває завантаження
    await feed(_msg(ADMIN, BTN_JOURNAL))
    assert "Журнал" in tg.sent(ADMIN)[-1].text

    # Питання з уточненням
    await feed(_msg(ADMIN, BTN_ASK))
    await feed(_msg(ADMIN, "Хто відповідає за якість?"))
    assert "начальник цеху" in tg.sent(ADMIN)[-1].text
    await feed(_msg(ADMIN, "А як з ним зв'язатися?"))
    an = bot.analyzer
    assert "Коваль Петро" in an.kb_seen[-1] and "майстра зміни" in an.kb_seen[-1]
    assert an.questions[-1][1][0]["content"] == "Хто відповідає за якість?"  # історія передається

    # База знань потрапляє в аналіз браку
    await feed(_msg(ADMIN, BTN_NEW))
    await feed(_msg(ADMIN, photo=True))
    await feed(_msg(ADMIN, BTN_DONE_PHOTOS))
    await feed(_msg(ADMIN, "Вал 20 мм"))
    assert "Коваль Петро" in an.kb_seen[-1]

    # Видалення
    await feed(_cb(ADMIN, "kbdel:1:yes"))
    async with sm() as s:
        from bot import kb as kb_store
        assert [x.title for x in await kb_store.list_docs(s)] == ["Регламент браку"]
