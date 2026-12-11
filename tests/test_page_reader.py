"""Тесты чтения страницы: стратегии, буфер и нормализация."""

from app import page_reader


def test_normalize_text_collapses_blank_lines():
    assert page_reader.normalize_text("  a\r\n\r\n\r\n b  ") == "a\n\nb"


def test_clean_html_drops_scripts_and_navigation():
    html = """
    <html><head><style>.x{}</style></head>
    <body>
      <nav>меню</nav>
      <h1>Заголовок</h1>
      <p>Первый абзац.</p>
      <script>alert(1)</script>
      <footer>подвал</footer>
    </body></html>
    """
    text = page_reader.clean_html(html)
    assert "Заголовок" in text
    assert "Первый абзац" in text
    assert "alert" not in text
    assert "меню" not in text
    assert "подвал" not in text


def test_browser_detection():
    assert page_reader.is_browser_process("chrome.exe")
    assert page_reader.is_browser_process("Yandex.exe")
    assert not page_reader.is_browser_process("notepad.exe")
    assert page_reader.is_browser_title("Статья - Google Chrome")
    assert not page_reader.is_browser_title("Блокнот")


def test_usable_url_rejects_internal_pages():
    assert page_reader.is_usable_url("https://example.com")
    assert page_reader.is_usable_url("http://example.com")
    assert not page_reader.is_usable_url("chrome://settings")
    assert not page_reader.is_usable_url("file:///tmp/a.html")
    assert not page_reader.is_usable_url("")


def _patch_window(
    monkeypatch,
    title="Статья - Google Chrome",
    process="chrome.exe",
):
    meta = {
        "hwnd": 42,
        "title": title,
        "process": process,
        "pid": 100,
    }
    monkeypatch.setattr(page_reader, "window_meta", lambda hwnd: dict(meta))
    monkeypatch.setattr(
        page_reader,
        "window_title",
        lambda hwnd: title,
    )


def test_read_page_prefers_uia(monkeypatch):
    _patch_window(monkeypatch)
    monkeypatch.setattr(
        page_reader,
        "_url_from_uia",
        lambda hwnd, timeout=2.0: "https://example.com/article",
    )
    monkeypatch.setattr(
        page_reader,
        "_text_from_uia",
        lambda hwnd, timeout=2.5: "Текст из UIA, достаточно длинный.",
    )
    result = page_reader.read_page(hwnd=42)
    assert result["ok"] is True
    assert result["source"] == "uia"
    assert result["browser"] is True
    assert "UIA" in result["text"]


def test_read_page_falls_back_to_clipboard(monkeypatch):
    _patch_window(monkeypatch)
    monkeypatch.setattr(
        page_reader, "_url_from_uia", lambda hwnd, timeout=2.0: ""
    )
    monkeypatch.setattr(
        page_reader,
        "_url_from_clipboard",
        lambda hwnd, timeout=3.0: "https://example.com/article",
    )
    monkeypatch.setattr(
        page_reader, "_text_from_uia", lambda hwnd, timeout=2.5: ""
    )
    monkeypatch.setattr(
        page_reader,
        "_text_from_clipboard",
        lambda hwnd, timeout=4.0: "Текст из буфера обмена. " * 5,
    )
    result = page_reader.read_page(hwnd=42)
    assert result["ok"] is True
    assert result["source"] == "clipboard"


def test_read_page_falls_back_to_fetch(monkeypatch):
    _patch_window(monkeypatch)
    monkeypatch.setattr(
        page_reader,
        "_url_from_uia",
        lambda hwnd, timeout=2.0: "https://example.com/article",
    )
    monkeypatch.setattr(
        page_reader, "_text_from_uia", lambda hwnd, timeout=2.5: ""
    )
    monkeypatch.setattr(
        page_reader,
        "_text_from_clipboard",
        lambda hwnd, timeout=4.0: "",
    )
    monkeypatch.setattr(
        page_reader,
        "_text_from_fetch",
        lambda url, max_chars=200000, timeout=15.0: "Текст из fetch.",
    )
    result = page_reader.read_page(hwnd=42, allow_clipboard=True)
    assert result["ok"] is True
    assert result["source"] == "fetch"


def test_read_page_reports_friendly_error(monkeypatch):
    _patch_window(monkeypatch, title="Блокнот", process="notepad.exe")
    monkeypatch.setattr(
        page_reader, "_url_from_uia", lambda hwnd, timeout=2.0: ""
    )
    monkeypatch.setattr(
        page_reader, "_text_from_uia", lambda hwnd, timeout=2.5: ""
    )
    monkeypatch.setattr(
        page_reader,
        "_text_from_clipboard",
        lambda hwnd, timeout=4.0: "",
    )
    # Никаких реальных запросов: тест должен быть полностью офлайн.
    monkeypatch.setattr(
        page_reader,
        "_text_from_fetch",
        lambda url, max_chars=200000, timeout=15.0: "",
    )
    result = page_reader.read_page(hwnd=42)
    assert result["ok"] is False
    assert result["error"]


def test_read_clipboard_text(monkeypatch):
    monkeypatch.setattr(
        page_reader, "_clipboard_get", lambda: "  скопированный текст  "
    )
    result = page_reader.read_clipboard_text()
    assert result["ok"] is True
    assert result["text"] == "скопированный текст"
