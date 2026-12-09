import io

import docx
import pytest

from bot.kb import UnsupportedFile, extract_text, title_from_filename


def test_txt_encodings():
    assert extract_text("Привіт".encode("utf-8"), "a.txt") == "Привіт"
    assert extract_text("Привіт".encode("cp1251"), "a.TXT") == "Привіт"


def test_docx_with_table():
    d = docx.Document()
    d.add_paragraph("Посадова інструкція майстра")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text = "Посада"
    t.rows[0].cells[1].text = "Майстер"
    buf = io.BytesIO()
    d.save(buf)
    text = extract_text(buf.getvalue(), "x.docx")
    assert "Посадова інструкція" in text and "Посада | Майстер" in text


def test_unsupported():
    with pytest.raises(UnsupportedFile):
        extract_text(b"", "a.doc")
    with pytest.raises(UnsupportedFile):
        extract_text(b"", "a.xlsx")


def test_title():
    assert title_from_filename("Орг_структура.docx") == "Орг структура"
