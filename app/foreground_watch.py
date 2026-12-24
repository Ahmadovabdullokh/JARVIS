"""Запоминает последнее внешнее окно.

Мини-панель всегда сверху и забирает фокус при клике. Чтобы «объяснить
экран» и «прочитать страницу» работали с тем окном, которое
пользователь смотрел до открытия панели, фоновый наблюдатель хранит
последнее активное окно не из процесса JARVIS.
"""

from __future__ import annotations

import os
import threading
import time

from app.logging import get_logger

log = get_logger(__name__)

_IGNORED_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
    "ApplicationManager_DesktopShellWindow",
}


def _window_class(hwnd):
    try:
        import win32gui

        return str(win32gui.GetClassName(hwnd) or "")
    except Exception:
        return ""


def _window_title(hwnd):
    try:
        import win32gui

        return str(win32gui.GetWindowText(hwnd) or "").strip()
    except Exception:
        return ""


def _window_pid(hwnd):
    try:
        import win32process

        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        return int(pid or 0)
    except Exception:
        return 0


def _process_name(pid):
    if not pid:
        return ""
    try:
        import psutil

        return str(psutil.Process(pid).name() or "")
    except Exception:
        return ""


def _is_own_process(pid):
    return bool(pid) and int(pid) == os.getpid()


def _monitor_rect(hwnd):
    try:
        import win32api

        monitor = win32api.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        info = win32api.GetMonitorInfo(monitor)
        return tuple(info.get("Monitor") or info.get("Work") or (0, 0, 0, 0))
    except Exception:
        return (0, 0, 0, 0)


def window_covers_monitor(hwnd):
    """Грубая проверка полноэкранного окна (игра/видео)."""

    try:
        import win32gui

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        return False
    mon_left, mon_top, mon_right, mon_bottom = _monitor_rect(hwnd)
    if mon_right <= mon_left or mon_bottom <= mon_top:
        return False
    width = right - left
    height = bottom - top
    mon_width = mon_right - mon_left
    mon_height = mon_bottom - mon_top
    return (
        left <= mon_left + 2
        and top <= mon_top + 2
        and width >= mon_width - 4
        and height >= mon_height - 4
    )


class ForegroundWatcher:
    def __init__(self, interval=0.35):
        self.interval = max(0.15, float(interval))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._snapshot = None

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_event = threading.Event()
            self._stop = stop_event
            thread = threading.Thread(
                target=self._loop,
                args=(stop_event,),
                name="JARVIS-ForegroundWatch",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self):
        with self._lock:
            stop_event = self._stop
            stop_event.set()
            thread = self._thread
        if (
            thread is not None
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=1.0)
        with self._lock:
            if self._thread is thread and (
                thread is None or not thread.is_alive()
            ):
                self._thread = None

    def _loop(self, stop_event):
        current = threading.current_thread()
        while not stop_event.is_set():
            with self._lock:
                if self._thread is not current:
                    return
            try:
                self.poll_once()
            except Exception as error:
                log.info(
                    "[FOREGROUND] %s: %s",
                    type(error).__name__,
                    error,
                )
            stop_event.wait(self.interval)

    def poll_once(self):
        import win32gui

        hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            return None
        pid = _window_pid(hwnd)
        if _is_own_process(pid):
            return None
        if not win32gui.IsWindowVisible(hwnd):
            return None
        title = _window_title(hwnd)
        if not title:
            return None
        name = _window_class(hwnd)
        if name in _IGNORED_CLASSES:
            return None
        snapshot = {
            "hwnd": hwnd,
            "title": title,
            "pid": pid,
            "process": _process_name(pid),
            "class": name,
            "fullscreen": window_covers_monitor(hwnd),
            "updated_at": time.time(),
        }
        with self._lock:
            self._snapshot = snapshot
        return snapshot

    def snapshot(self):
        with self._lock:
            return dict(self._snapshot) if self._snapshot else None

    def last_external_window(self):
        return self.snapshot()


_WATCHER = ForegroundWatcher()


def get_foreground_watcher():
    return _WATCHER


def start_foreground_watcher():
    _WATCHER.start()
    return _WATCHER


def stop_foreground_watcher():
    _WATCHER.stop()


def get_last_external_window():
    snapshot = _WATCHER.snapshot()
    if snapshot:
        return snapshot
    try:
        return _WATCHER.poll_once()
    except Exception:
        return None
