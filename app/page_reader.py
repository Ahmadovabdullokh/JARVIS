"""Чтение текста открытой страницы для мини-ассистента.

Стратегии идут по цепочке, каждая с таймаутом:
UIA → буфер обмена → requests/BeautifulSoup → Playwright.

Буфер обмена сохраняется и восстанавливается. Текст живёт только в
памяти и не пишется на диск.
"""

from __future__ import annotations

import re
import threading
import time

from app.logging import get_logger
from app.screen_capture import (
    activate_window,
    window_meta,
    window_title,
)

log = get_logger(__name__)

BROWSER_PROCESSES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "opera.exe",
    "brave.exe",
    "yandex.exe",
    "browser.exe",
    "vivaldi.exe",
    "chromium.exe",
    "arc.exe",
    "librewolf.exe",
    "waterfox.exe",
}

BROWSER_TITLE_MARKERS = (
    "google chrome",
    "microsoft edge",
    "mozilla firefox",
    "opera",
    "brave",
    "yandex",
    "яндекс",
    "vivaldi",
    "chromium",
)

_NON_HTTP_PREFIXES = (
    "chrome://",
    "edge://",
    "about:",
    "devtools://",
    "view-source:",
    "opera://",
    "brave://",
    "vivaldi://",
    "yandex://",
    "file://",
)

_TRANSLATE_URL_MARKERS = (
    "translate.google.",
    "translate.yandex.",
)


def normalize_text(text):
    """Нормализует переводы строк и убирает лишние пустые строки."""

    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    result = []
    blank = 0
    for line in lines:
        if line:
            result.append(line)
            blank = 0
        elif result and blank < 1:
            result.append("")
            blank += 1
    return "\n".join(result).strip()


def truncate_text(text, max_chars):
    text = str(text or "")
    limit = max(1000, int(max_chars or 200000))
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip() + "\n\n[… текст обрезан]", True


def clean_html(html, max_chars=200000):
    """Извлекает читаемый текст из HTML без скриптов и навигации."""

    html = str(html or "")
    limit = max(1000, int(max_chars or 200000))
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(
            [
                "script",
                "style",
                "noscript",
                "template",
                "svg",
                "nav",
                "footer",
                "header",
                "aside",
                "form",
                "button",
            ]
        ):
            tag.decompose()
        parts = []
        for node in soup.find_all(
            ["h1", "h2", "h3", "h4", "p", "li", "blockquote", "pre", "td"]
        ):
            value = node.get_text(" ", strip=True)
            if value:
                parts.append(value)
        if not parts:
            parts = [soup.get_text("\n", strip=True)]
        text = "\n".join(parts)
    except Exception:
        text = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", html)
        text = re.sub(r"(?s)<[^>]+>", "\n", text)
        try:
            import html as html_module

            text = html_module.unescape(text)
        except Exception:
            pass
    text = normalize_text(text)
    return truncate_text(text, limit)[0]


def is_browser_process(name):
    return str(name or "").strip().lower() in BROWSER_PROCESSES


def is_browser_title(title):
    lowered = str(title or "").lower()
    return any(marker in lowered for marker in BROWSER_TITLE_MARKERS)


def is_usable_url(url):
    value = str(url or "").strip()
    if not value:
        return False
    lowered = value.lower()
    if lowered.startswith(_NON_HTTP_PREFIXES):
        return False
    return lowered.startswith(("http://", "https://"))


def _run_with_timeout(func, timeout, default=None):
    """Запускает функцию в daemon-потоке и не даёт ей зависнуть."""

    result = {"value": default, "error": None}

    def worker():
        try:
            result["value"] = func()
        except Exception as error:
            result["error"] = error

    thread = threading.Thread(
        target=worker,
        name="JARVIS-PageReaderStep",
        daemon=True,
    )
    thread.start()
    thread.join(timeout=max(0.2, float(timeout or 3.0)))
    if thread.is_alive():
        return default
    if result["error"] is not None:
        log.info(
            "[PAGE] Шаг чтения не удался: %s: %s",
            type(result["error"]).__name__,
            result["error"],
        )
        return default
    return result["value"]


def _clipboard_get():
    try:
        import pyperclip

        return str(pyperclip.paste() or "")
    except Exception:
        return ""


def _clipboard_set(text):
    try:
        import pyperclip

        pyperclip.copy(str(text or ""))
        return True
    except Exception:
        return False


def _send_hotkey(*keys):
    try:
        import pyautogui

        pyautogui.hotkey(*keys, interval=0.05)
        return True
    except Exception:
        return False


def _url_from_uia(hwnd, timeout=2.0):
    def read():
        from pywinauto import Desktop

        app = Desktop(backend="uia").window(handle=int(hwnd))
        candidates = (
            {"auto_id": "addressEditBox", "control_type": "Edit"},
            {"auto_id": "omnibox", "control_type": "Edit"},
            {"auto_id": "urlbar-input", "control_type": "Edit"},
            {
                "control_type": "Edit",
                "name_re": r".*(адрес|address|поиск|search|url).*",
            },
        )
        for query in candidates:
            try:
                control = app.child_window(**query)
                if not control.exists(timeout=0.35):
                    continue
                value = ""
                try:
                    value = str(control.get_value() or "").strip()
                except Exception:
                    value = ""
                if not value:
                    value = str(control.window_text() or "").strip()
                if is_usable_url(value):
                    return value
            except Exception:
                continue
        return ""

    return _run_with_timeout(read, timeout, "")


def _url_from_clipboard(hwnd, timeout=3.0):
    def read():
        old = _clipboard_get()
        try:
            activate_window(hwnd)
            time.sleep(0.12)
            if not _send_hotkey("ctrl", "l"):
                return ""
            time.sleep(0.08)
            if not _send_hotkey("ctrl", "c"):
                return ""
            time.sleep(0.18)
            value = _clipboard_get().strip()
            _send_hotkey("esc")
            return value if is_usable_url(value) else ""
        finally:
            _clipboard_set(old)

    return _run_with_timeout(read, timeout, "")


def _text_from_uia(hwnd, timeout=2.5):
    def read():
        from pywinauto import Desktop

        app = Desktop(backend="uia").window(handle=int(hwnd))
        for query in (
            {"control_type": "Document"},
            {"control_type": "Edit"},
        ):
            try:
                control = app.child_window(**query)
                if not control.exists(timeout=0.5):
                    continue
                value = str(control.window_text() or "").strip()
                if len(value) >= 40:
                    return value
            except Exception:
                continue
        return ""

    return _run_with_timeout(read, timeout, "")


def _text_from_clipboard(hwnd, timeout=4.0):
    def read():
        old = _clipboard_get()
        try:
            activate_window(hwnd)
            time.sleep(0.12)
            # Ctrl+L → Esc возвращает фокус из адресной строки в страницу.
            _send_hotkey("ctrl", "l")
            time.sleep(0.06)
            _send_hotkey("esc")
            time.sleep(0.08)
            if not _send_hotkey("ctrl", "a"):
                return ""
            time.sleep(0.06)
            if not _send_hotkey("ctrl", "c"):
                return ""
            time.sleep(0.22)
            return _clipboard_get().strip()
        finally:
            _clipboard_set(old)

    return _run_with_timeout(read, timeout, "")


def _text_from_fetch(url, max_chars=200000, timeout=15.0):
    if not is_usable_url(url):
        return ""
    try:
        import requests

        response = requests.get(
            url,
            timeout=max(3.0, float(timeout)),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36 JARVIS"
                )
            },
        )
        response.raise_for_status()
        content_type = str(
            response.headers.get("Content-Type", "")
        ).lower()
        if "html" not in content_type and "text" not in content_type:
            return ""
        return clean_html(response.text, max_chars=max_chars)
    except Exception as error:
        log.info(
            "[PAGE] fetch не удался: %s: %s",
            type(error).__name__,
            error,
        )
        return ""


def _text_from_playwright(url, max_chars=200000, timeout=25.0):
    if not is_usable_url(url):
        return ""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return ""
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=max(5.0, float(timeout)) * 1000,
                )
                text = page.inner_text("body")
            finally:
                browser.close()
        return truncate_text(normalize_text(text), max_chars)[0]
    except Exception as error:
        log.info(
            "[PAGE] Playwright не удался: %s: %s",
            type(error).__name__,
            error,
        )
        return ""


def _friendly_error(title, process, browser):
    if browser:
        return (
            "Браузер не отдал текст страницы. Нажмите на страницу, "
            "выделите всё (Ctrl+A), скопируйте (Ctrl+C) и повторите. "
            "Если это PDF или картинка — используйте «Объяснить экран»."
        )
    if title:
        return (
            "Не удалось прочитать текст из этого окна. "
            "Выделите текст и скопируйте его, затем повторите."
        )
    return (
        "Не найдено активное окно. Откройте страницу или документ "
        "и повторите."
    )


def read_page(
    hwnd=None,
    allow_clipboard=True,
    timeout=3.0,
    max_chars=200000,
    fetch_timeout=15.0,
):
    """Читает текст открытой страницы/окна.

    Возвращает словарь с текстом, метаданными и источником стратегии.
    """

    started = time.time()
    hwnd = int(hwnd or 0)
    if not hwnd:
        try:
            from app.foreground_watch import get_last_external_window

            external = get_last_external_window()
            if external:
                hwnd = int(external.get("hwnd") or 0)
        except Exception:
            hwnd = 0
    if not hwnd:
        try:
            import win32gui

            hwnd = int(win32gui.GetForegroundWindow() or 0)
        except Exception:
            hwnd = 0

    meta = window_meta(hwnd) if hwnd else {
        "hwnd": 0,
        "title": "",
        "process": "",
        "pid": 0,
    }
    title = meta.get("title") or window_title(hwnd)
    process = meta.get("process") or ""
    browser = is_browser_process(process) or is_browser_title(title)
    errors = []

    url = ""
    if browser:
        url = _url_from_uia(hwnd, timeout=timeout)
        if not url and allow_clipboard:
            url = _url_from_clipboard(hwnd, timeout=timeout + 1.0)
        if not url:
            errors.append("url")

    text = ""
    source = ""
    if hwnd:
        text = _text_from_uia(hwnd, timeout=timeout)
        if text:
            source = "uia"

    if not text and hwnd and allow_clipboard:
        candidate = _text_from_clipboard(hwnd, timeout=timeout + 1.5)
        candidate = normalize_text(candidate)
        # Случайно скопированный URL — не текст страницы.
        if len(candidate) >= 80 and not is_usable_url(candidate):
            text = candidate
            source = "clipboard"

    if not text and url:
        candidate = _text_from_fetch(
            url,
            max_chars=max_chars,
            timeout=fetch_timeout,
        )
        if candidate:
            text = candidate
            source = "fetch"

    if not text and url:
        candidate = _text_from_playwright(
            url,
            max_chars=max_chars,
            timeout=fetch_timeout + 10.0,
        )
        if candidate:
            text = candidate
            source = "playwright"

    text = normalize_text(text)
    text, truncated = truncate_text(text, max_chars)
    ok = bool(text)
    result = {
        "ok": ok,
        "hwnd": int(hwnd or 0),
        "title": title,
        "process": process,
        "browser": bool(browser),
        "url": url,
        "source": source,
        "text": text,
        "chars": len(text),
        "truncated": bool(truncated),
        "elapsed": round(time.time() - started, 2),
        "errors": errors,
        "error": "" if ok else _friendly_error(title, process, browser),
    }
    log.info(
        "[PAGE] title=%r browser=%s source=%s chars=%s elapsed=%.2f",
        title[:120],
        browser,
        source,
        len(text),
        result["elapsed"],
    )
    return result


def read_clipboard_text(max_chars=200000):
    """Резервный вариант: прочитать то, что пользователь уже скопировал."""

    text = normalize_text(_clipboard_get())
    text, truncated = truncate_text(text, max_chars)
    return {
        "ok": bool(text),
        "title": "Буфер обмена",
        "url": "",
        "process": "",
        "browser": False,
        "source": "clipboard-only",
        "text": text,
        "chars": len(text),
        "truncated": bool(truncated),
        "elapsed": 0.0,
        "errors": [],
        "error": "" if text else "Буфер обмена пуст или содержит не текст.",
    }
