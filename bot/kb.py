"""База знань: витяг тексту з файлів і збірка контексту для Claude."""
from __future__ import annotations

import io
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import KnowledgeDoc, User

# ~1.5 млн символів ≈ кілька сотень тисяч токенів — із запасом вміщується в контекст Claude
KB_MAX_CHARS = 1_500_000
SUPPORTED = ".pdf, .docx, .txt, .md, .csv"


class UnsupportedFile(Exception):
    pass


def extract_text(data: bytes, filename: str) -> str:
    name = filename.lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        text = "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
    elif name.endswith(".docx"):
        import docx

        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                parts.append(" | ".join(cells))
        text = "\n".join(parts)
    elif name.endswith((".txt", ".md", ".csv")):
        for enc in ("utf-8-sig", "cp1251"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise UnsupportedFile("Не вдалося прочитати кодування файлу")
    elif name.endswith(".doc"):
        raise UnsupportedFile("Старий формат .doc не підтримується — збережіть файл як .docx або PDF")
    else:
        raise UnsupportedFile(f"Підтримуються файли: {SUPPORTED}")
    return text.strip()


def title_from_filename(filename: str) -> str:
    return filename.rsplit(".", 1)[0].replace("_", " ").strip() or filename


# ---------- Зберігання ----------

async def list_docs(s: AsyncSession) -> list[KnowledgeDoc]:
    return list(await s.scalars(select(KnowledgeDoc).order_by(KnowledgeDoc.id)))


async def total_chars(s: AsyncSession, exclude_id: int | None = None) -> int:
    return sum(len(d.text) for d in await list_docs(s) if d.id != exclude_id)


async def save_doc(s: AsyncSession, user: User, title: str, text: str, file_id: str | None) -> tuple[KnowledgeDoc, bool]:
    """Зберегти документ. Документ з такою ж назвою замінюється. Повертає (документ, чи замінено)."""
    existing = await s.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == title))
    if existing:
        existing.text, existing.file_id, existing.uploaded_by_id = text, file_id, user.id
        await s.flush()
        return existing, True
    doc = KnowledgeDoc(title=title, text=text, file_id=file_id, uploaded_by_id=user.id)
    s.add(doc)
    await s.flush()
    return doc, False


async def build_context(s: AsyncSession) -> str:
    """Уся база знань одним текстом. Порядок стабільний (за id), щоб працював кеш промпта."""
    docs = await list_docs(s)
    if not docs:
        return ""
    parts = [
        f'<document id="{d.id}" title="{escape(d.title, quote=True)}">\n{d.text}\n</document>' for d in docs
    ]
    return "<knowledge_base>\n" + "\n\n".join(parts) + "\n</knowledge_base>"
