from bot.ui import split_text


def test_split_text():
    text = "\n".join(["рядок " * 50] * 40)
    chunks = split_text(text, 1000)
    assert all(len(c) <= 1000 for c in chunks)
    assert "".join(c.replace("\n", "") for c in chunks) == text.replace("\n", "")
