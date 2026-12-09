"""Аналіз фото браку та журналу за допомогою Claude."""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field

import anthropic

from .db import STATUS_TITLES, Report

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

DEFECT_SYSTEM = """Ти — досвідчений інженер з контролю якості на виробництві.
Тобі надсилають фото браку (деталь, виріб, вузол, обладнання) і, можливо, назву деталі.
Уважно роздивись фото та визнач:
- що саме видно і який це тип дефекту;
- найімовірніші причини;
- наскільки це серйозно;
- конкретні кроки, як виправити дефект і як запобігти повторенню.
Якщо надано базу знань компанії (орг. структура, посадові інструкції, процеси),
спирайся на неї: рекомендуй дії згідно з інструкціями компанії, посилайся на назву документа
і вкажи, хто за орг. структурою відповідальний або кого треба повідомити.
Не вигадуй посад і процедур, яких немає в базі знань.
Будь конкретним і практичним, без води. Якщо по фото неможливо зробити висновок —
чесно скажи, чого не вистачає (інший ракурс, ближче, вимір тощо).
Відповідай українською мовою."""

DEFECT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "Що видно на фото, 1-3 речення"},
        "defect_type": {"type": "string", "description": "Коротка назва типу дефекту, 1-4 слова"},
        "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "probable_causes": {"type": "array", "items": {"type": "string"}},
        "recommendations": {"type": "array", "items": {"type": "string"}},
        "responsible": {
            "type": "string",
            "description": "Хто відповідальний / кого повідомити за орг. структурою з бази знань; порожньо, якщо невідомо",
        },
        "missing_info": {
            "type": "string",
            "description": "Чого не вистачає для точнішого висновку; порожній рядок, якщо всього достатньо",
        },
    },
    "required": ["summary", "defect_type", "severity", "probable_causes", "recommendations", "responsible",
                 "missing_info"],
    "additionalProperties": False,
}

JOURNAL_SYSTEM = """Ти — аналітик з якості на виробництві. Тобі дають журнал звітів про брак і неполадки.
Зроби стислий, практичний аналіз українською мовою для керівника:
1. Загальна картина (скільки, що переважає).
2. Повторювані проблеми та ймовірні системні причини.
3. Що виконано, а що ні — особливо прострочені й критичні відкриті звіти (з номерами #).
4. 3–5 конкретних рекомендацій, що зробити в першу чергу.
Пиши звичайним текстом без Markdown-розмітки (без **, #, таблиць), списки — через «•» або цифри.
Не вигадуй даних, яких немає в журналі."""

ASK_SYSTEM = """Ти — помічник працівників компанії. Відповідай на питання про орг. структуру,
посадові інструкції та робочі процеси, спираючись ЛИШЕ на базу знань компанії, надану вище.
Наприкінці відповіді вкажи джерело: «Джерело: <назва документа>».
Якщо в базі знань відповіді немає — так і скажи і порадь, до кого звернутися (якщо це видно з орг. структури).
Не вигадуй правил, посад і контактів.
Відповідай українською, стисло й по суті. Пиши звичайним текстом без Markdown-розмітки
(без **, #, таблиць), списки — через «•» або цифри."""


@dataclass
class DefectAnalysis:
    summary: str = ""
    defect_type: str = ""
    severity: str = ""
    probable_causes: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    responsible: str = ""
    missing_info: str = ""


class AIUnavailable(Exception):
    pass


class Analyzer:
    def __init__(self, model: str, api_key: str | None = None):
        self.model = model
        try:
            self.client: anthropic.AsyncAnthropic | None = (
                anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
            )
        except anthropic.AnthropicError:
            log.warning("Claude API не налаштовано — AI-аналіз вимкнено")
            self.client = None

    @staticmethod
    def _system(instructions: str, kb: str = "") -> list[dict]:
        """База знань іде першою і позначена для кешування: однаковий префікс
        для всіх запитів, тож повторні звернення оплачуються значно дешевше."""
        blocks: list[dict] = []
        if kb:
            blocks.append({
                "type": "text",
                "text": "База знань компанії:\n\n" + kb,
                "cache_control": {"type": "ephemeral"},
            })
        blocks.append({"type": "text", "text": instructions})
        return blocks

    async def _create(self, **kwargs):
        if self.client is None:
            raise AIUnavailable("Не налаштовано ANTHROPIC_API_KEY")
        try:
            resp = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                **kwargs,
            )
        except anthropic.AuthenticationError as e:
            raise AIUnavailable("Невірний або відсутній ключ Claude API") from e
        except anthropic.RateLimitError as e:
            raise AIUnavailable("Перевищено ліміт запитів до Claude, спробуйте пізніше") from e
        except anthropic.APIStatusError as e:
            log.exception("Claude API error, request_id=%s", getattr(e, "request_id", None))
            raise AIUnavailable(f"Помилка Claude API ({e.status_code})") from e
        except anthropic.APIConnectionError as e:
            raise AIUnavailable("Немає з'єднання з Claude API") from e
        except anthropic.AnthropicError as e:  # напр., не знайдено облікових даних
            raise AIUnavailable(f"Claude API недоступний: {e}") from e
        if resp.stop_reason == "refusal":
            raise AIUnavailable("Claude відмовився аналізувати цей запит")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise AIUnavailable("Порожня відповідь від Claude")
        return text

    async def analyze_defect(
        self, images: list[tuple[bytes, str]], part_name: str = "", note: str = "", kb: str = ""
    ) -> DefectAnalysis:
        content: list[dict] = []
        for data, media_type in images[:5]:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": base64.standard_b64encode(data).decode(),
                    },
                }
            )
        prompt = "Проаналізуй брак на фото."
        if part_name:
            prompt += f"\nДеталь / виріб: {part_name}"
        if note:
            prompt += f"\nКоментар працівника: {note}"
        content.append({"type": "text", "text": prompt})

        text = await self._create(
            system=self._system(DEFECT_SYSTEM, kb),
            messages=[{"role": "user", "content": content}],
            output_config={
                "effort": "medium",
                "format": {"type": "json_schema", "schema": DEFECT_SCHEMA},
            },
        )
        data = json.loads(text)
        return DefectAnalysis(**{k: data.get(k, v) for k, v in DefectAnalysis().__dict__.items()})

    async def analyze_journal(self, reports: list[Report]) -> str:
        lines = [journal_line(r) for r in reports]
        return await self._create(
            system=self._system(JOURNAL_SYSTEM),
            messages=[{"role": "user", "content": "Журнал звітів:\n\n" + "\n\n".join(lines)}],
            output_config={"effort": "medium"},
        )


    async def ask(self, question: str, kb: str, history: list[dict] | None = None) -> str:
        """Питання до бази знань. history — попередні репліки [{role, content}]."""
        messages = list(history or []) + [{"role": "user", "content": question}]
        return await self._create(
            system=self._system(ASK_SYSTEM, kb),
            messages=messages,
            output_config={"effort": "low"},
        )


def journal_line(r: Report) -> str:
    parts = [
        f"#{r.id} | {r.created_at:%Y-%m-%d} | {STATUS_TITLES[r.status]} | автор: {r.author.title}",
        f"деталь: {r.part_name or '—'}; тип: {r.ai_defect_type or '—'}; серйозність: {r.ai_severity or '—'}",
    ]
    if r.description:
        parts.append(f"що сталося: {r.description}")
    if r.proposal:
        parts.append(f"пропозиція автора: {r.proposal}")
    if r.resolution:
        parts.append(f"рішення: {r.resolution}")
    if r.resolved_at:
        parts.append(f"закрито: {r.resolved_at:%Y-%m-%d}")
    return "\n".join(parts)
