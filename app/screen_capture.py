"""Захват экрана, активного окна и области для мини-ассистента.

Модуль не зависит от UI: возвращает PIL-изображения и метаданные.
Своё окно (JARVIS MINI) можно временно спрятать через ``hidden_window``,
чтобы ассистент не переводил сам себя.
"""

from __future__ import annotations

import ctypes
import io
import os
import time
from contextlib import contextmanager
from ctypes import wintypes

from PIL import Image, ImageGrab

from app.logging import get_logger

log = get_logger(__name__)

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PW_RENDERFULLCONTENT = 0x00000002
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20
LWA_ALPHA = 0x00000002
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

# 64-bit handles must not be truncated to int.
user32.GetWindowDC.restype = wintypes.HDC
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.GetWindowRect.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.RECT),
]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [
    wintypes.HWND,
    wintypes.LPWSTR,
    ctypes.c_int,
]
user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.PrintWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    wintypes.UINT,
]
gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
gdi32.CreateRoundRectRgn.argtypes = [
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
]
user32.SetWindowRgn.argtypes = [
    wintypes.HWND,
    wintypes.HRGN,
    wintypes.BOOL,
]
dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.UINT,
]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


def normalize_rect(rect):
    """Приводит (x, y, width, height) к положительным целым."""

    if not rect or len(rect) != 4:
        raise ValueError("Ожидался прямоугольник (x, y, width, height).")
    x, y, width, height = (int(value) for value in rect)
    return x, y, max(1, width), max(1, height)


def get_virtual_screen_rect():
    """Возвращает (left, top, width, height) виртуального рабочего стола."""

    try:
        left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if width > 0 and height > 0:
            return left, top, width, height
    except Exception:
        pass
    try:
        width, height = ImageGrab.grab().size
        return 0, 0, int(width), int(height)
    except Exception:
        return 0, 0, 1280, 720


def get_primary_screen_rect():
    try:
        width = int(user32.GetSystemMetrics(0))
        height = int(user32.GetSystemMetrics(1))
        if width > 0 and height > 0:
            return 0, 0, width, height
    except Exception:
        pass
    return get_virtual_screen_rect()


def window_rect(hwnd):
    """Прямоугольник окна без тени (DWM extended frame bounds)."""

    hwnd = int(hwnd or 0)
    if not hwnd:
        raise ValueError("Не указано окно.")
    rect = wintypes.RECT()
    try:
        result = dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if result != 0:
            raise OSError(result)
    except Exception as error:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise OSError(
                "Не удалось получить размеры окна."
            ) from error
    left = int(rect.left)
    top = int(rect.top)
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        raise ValueError("Окно свёрнуто или имеет нулевой размер.")
    return left, top, width, height


def window_title(hwnd):
    try:
        length = int(user32.GetWindowTextLengthW(int(hwnd)))
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(int(hwnd), buffer, length + 1)
        return str(buffer.value or "").strip()
    except Exception:
        return ""


def window_pid(hwnd):
    try:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def window_process(hwnd):
    pid = window_pid(hwnd)
    if not pid:
        return ""
    try:
        import psutil

        return str(psutil.Process(pid).name() or "")
    except Exception:
        return ""


def is_own_window(hwnd):
    return bool(hwnd) and window_pid(hwnd) == os.getpid()


def window_meta(hwnd):
    return {
        "hwnd": int(hwnd or 0),
        "title": window_title(hwnd),
        "process": window_process(hwnd),
        "pid": window_pid(hwnd),
    }


def _capture_window_printwindow(hwnd):
    left, top, width, height = window_rect(hwnd)
    hdc = user32.GetWindowDC(hwnd)
    if not hdc:
        raise OSError("GetWindowDC вернул пустой handle.")
    memdc = gdi32.CreateCompatibleDC(hdc)
    bitmap = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old_bitmap = gdi32.SelectObject(memdc, bitmap)
    try:
        printed = user32.PrintWindow(hwnd, memdc, PW_RENDERFULLCONTENT)
        if not printed:
            raise OSError("PrintWindow не смог отрисовать окно.")

        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height  # top-down
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0
        info = BITMAPINFO()
        info.bmiHeader = header

        buffer = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(
            memdc,
            bitmap,
            0,
            height,
            buffer,
            ctypes.byref(info),
            0,
        )
        if not lines:
            raise OSError("GetDIBits не вернул строки изображения.")
        image = Image.frombuffer(
            "RGB",
            (width, height),
            buffer,
            "raw",
            "BGRX",
            0,
            1,
        )
        return image.copy(), (left, top, width, height)
    finally:
        try:
            gdi32.SelectObject(memdc, old_bitmap)
        except Exception:
            pass
        try:
            gdi32.DeleteObject(bitmap)
        except Exception:
            pass
        try:
            gdi32.DeleteDC(memdc)
        except Exception:
            pass
        try:
            user32.ReleaseDC(hwnd, hdc)
        except Exception:
            pass


def capture_window(hwnd):
    """Снимок окна, даже если оно перекрыто другими окнами."""

    try:
        image, _rect = _capture_window_printwindow(hwnd)
        if image.getbbox() is not None:
            return image
    except Exception as error:
        log.info(
            "[SCREEN] PrintWindow не удался: %s: %s",
            type(error).__name__,
            error,
        )

    left, top, width, height = window_rect(hwnd)
    return ImageGrab.grab(bbox=(left, top, left + width, top + height))


def capture_fullscreen(all_screens=True):
    try:
        return ImageGrab.grab(all_screens=bool(all_screens))
    except Exception:
        return ImageGrab.grab()


def capture_region(rect):
    x, y, width, height = normalize_rect(rect)
    return ImageGrab.grab(bbox=(x, y, x + width, y + height))


def capture_active_window(preferred_hwnd=None):
    """Снимок активного/последнего внешнего окна и его метаданные."""

    hwnd = int(preferred_hwnd or 0)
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
            hwnd = int(user32.GetForegroundWindow() or 0)
        except Exception:
            hwnd = 0
    if not hwnd or is_own_window(hwnd):
        return capture_fullscreen(), {
            "mode": "fullscreen",
            "title": "",
            "process": "",
            "hwnd": 0,
        }

    meta = window_meta(hwnd)
    meta["mode"] = "window"
    try:
        return capture_window(hwnd), meta
    except Exception as error:
        log.info(
            "[SCREEN] Окно не снято, fallback на весь экран: %s",
            error,
        )
        meta["mode"] = "fullscreen-fallback"
        return capture_fullscreen(), meta


@contextmanager
def hidden_window(hwnd, delay=0.12):
    """Прячет окно на время снимка и возвращает без активации."""

    hwnd = int(hwnd or 0)
    if not hwnd:
        yield
        return
    try:
        user32.ShowWindow(hwnd, SW_HIDE)
        time.sleep(max(0.0, float(delay)))
    except Exception:
        pass
    try:
        yield
    finally:
        try:
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        except Exception:
            pass


def image_to_jpeg(image, max_side=1600, quality=80):
    """Уменьшает изображение и кодирует в JPEG для vision-модели."""

    image = image.convert("RGB")
    limit = max(320, int(max_side or 1600))
    if max(image.size) > limit:
        image = image.copy()
        image.thumbnail((limit, limit), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(
        buffer,
        format="JPEG",
        quality=max(30, min(95, int(quality or 80))),
        optimize=True,
    )
    return buffer.getvalue()


def image_to_png_bytes(image):
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def set_topmost(hwnd, enabled=True):
    try:
        user32.SetWindowPos(
            int(hwnd),
            HWND_TOPMOST if enabled else 0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def set_tool_window(hwnd, enabled=True):
    """Убирает окно из Alt+Tab и с панели задач."""

    try:
        style = user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE)
        if enabled:
            style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        else:
            style = (style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
        user32.SetWindowLongW(int(hwnd), GWL_EXSTYLE, style)
    except Exception:
        pass


def set_no_activate(hwnd, enabled=True):
    try:
        style = user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE)
        style = (
            (style | WS_EX_NOACTIVATE)
            if enabled
            else (style & ~WS_EX_NOACTIVATE)
        )
        user32.SetWindowLongW(int(hwnd), GWL_EXSTYLE, style)
    except Exception:
        pass


def set_opacity(hwnd, opacity):
    """Прозрачность 0..1 через layered window."""

    try:
        value = max(0.2, min(1.0, float(opacity)))
        style = user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE)
        if value >= 0.999:
            # WebView2 плохо переносит WS_EX_LAYERED: окно может
            # стать чёрным. При 100% прозрачности снимаем стиль.
            user32.SetWindowLongW(
                int(hwnd),
                GWL_EXSTYLE,
                style & ~WS_EX_LAYERED,
            )
            return
        user32.SetWindowLongW(
            int(hwnd),
            GWL_EXSTYLE,
            style | WS_EX_LAYERED,
        )
        user32.SetLayeredWindowAttributes(
            int(hwnd),
            0,
            int(255 * value),
            LWA_ALPHA,
        )
    except Exception:
        pass


def set_circular_region(hwnd, size):
    """Обрезает окно по кругу (для кнопки 64×64)."""

    try:
        diameter = max(16, int(size))
        region = gdi32.CreateRoundRectRgn(
            0,
            0,
            diameter + 1,
            diameter + 1,
            diameter,
            diameter,
        )
        user32.SetWindowRgn(int(hwnd), region, True)
    except Exception:
        pass


def clear_window_region(hwnd):
    try:
        user32.SetWindowRgn(int(hwnd), None, True)
    except Exception:
        pass


def activate_window(hwnd):
    """Поднимает окно и пытается передать ему фокус."""

    hwnd = int(hwnd or 0)
    if not hwnd:
        return False
    try:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False
