import ctypes
import json
import os
import sys
import threading
import time
from contextlib import contextmanager

from app.logging import get_logger
from app.paths import DATA_DIR, ensure_runtime_dirs, resource_path

log = get_logger(__name__)


def _enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _screen_size():
    try:
        width = ctypes.windll.user32.GetSystemMetrics(0)
        height = ctypes.windll.user32.GetSystemMetrics(1)
    except Exception:
        width, height = 1440, 900
    return width, height


def _window_geometry():
    screen_w, screen_h = _screen_size()
    width = min(1440, max(1000, screen_w - 100))
    height = min(920, max(640, screen_h - 100))
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 2 - 24)
    return width, height, x, y


def _find_hwnd(timeout=5.0, title_contains=None):
    """Возвращает hwnd окна текущего процесса.

    ``title_contains`` обязателен, когда в процессе два окна: главный
    HUD и мини-ассистент. Иначе легко спрятать/переместить не то окно.
    """

    import win32gui
    import win32process

    pid = os.getpid()
    needle = str(title_contains or "").strip().lower()
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def _cb(hwnd, _param, _found=found):
            if not win32gui.IsWindowVisible(hwnd):
                return
            _, window_pid = win32process.GetWindowThreadProcessId(hwnd)
            if window_pid != pid:
                return
            title = str(win32gui.GetWindowText(hwnd) or "")
            if not title:
                return
            if needle and needle not in title.lower():
                return
            _found.append(hwnd)

        win32gui.EnumWindows(_cb, None)
        if found:
            return found[0]
        time.sleep(0.1)
    return 0


MAIN_TITLE = "J.A.R.V.I.S."
MINI_TITLE = "JARVIS MINI"
MINI_STATE_FILE = "mini_assistant.json"


class JarvisBridgeApi:
    """pywebview js_api: exposes rpc() to the HUD page.

    Every request arrives as a JSON string and is answered with a JSON
    string, so the frontend protocol stays identical to the old bridge.
    """

    def __init__(
        self,
        bridge,
        smoke=False,
        consumer="desktop",
        title_contains=None,
        is_main=True,
    ):
        self._bridge = bridge
        self._smoke = smoke
        self._consumer = str(consumer or "desktop")
        self._title_contains = title_contains
        self._is_main = bool(is_main)
        self._window = None
        self._tray = None
        self._runtime_started = False
        self._services_started = False
        self._quitting = False
        self._controller = None

    def _attach_window(self, window):
        self._window = window
        try:
            window.events.loaded += self._on_loaded
        except Exception:
            pass

    def _on_loaded(self):
        if not self._is_main:
            if self._controller is not None:
                self._controller.initialize()
            return
        self._start_runtime()
        if self._controller is not None:
            try:
                self._controller.initialize()
            except Exception as error:
                log.info(
                    f"[MINI] initialize из главного окна: {error}"
                )
        threading.Thread(
            target=self._place_window,
            name="JARVIS-Place",
            daemon=True,
        ).start()

    def _place_window(self):
        _width, _height, x, y = _window_geometry()
        hwnd = _find_hwnd(title_contains=self._title_contains)
        if hwnd:
            try:
                import win32gui

                win32gui.SetWindowPos(
                    hwnd,
                    0,
                    x,
                    y,
                    0,
                    0,
                    0x0001 | 0x0004,
                )
            except Exception:
                pass

    def _start_runtime(self):
        if self._runtime_started:
            return
        self._runtime_started = True
        log.info("[WEB LAUNCHER] WebView2 window ready.")
        if self._smoke:
            threading.Timer(3.0, self.quit_app).start()

    def _start_services(self):
        if not self._is_main or self._services_started:
            return
        self._services_started = True
        log.info("[WEB LAUNCHER] Starting JARVIS services.")
        self._bridge.start(start_backend=not self._smoke)
        threading.Thread(
            target=self._start_tray,
            name="JARVIS-Tray",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._unlock_watch_loop,
            name="JARVIS-Unlock",
            daemon=True,
        ).start()

    @staticmethod
    def _input_desktop_name():
        """Name of the current input desktop: 'Default' when unlocked,
        'Winlogon' while the workstation is locked."""
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            hdesk = user32.OpenInputDesktop(0, False, 0x02000000)
            if not hdesk:
                return None
            try:
                buf = ctypes.create_unicode_buffer(256)
                needed = wintypes.DWORD(0)
                if not user32.GetUserObjectInformationW(
                    hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)
                ):
                    return None
                return buf.value
            finally:
                user32.CloseDesktop(hdesk)
        except Exception:
            return None

    def _unlock_watch_loop(self):
        was_locked = False
        while not self._quitting:
            try:
                name = self._input_desktop_name()
                locked = name not in (None, "Default")
                if was_locked and name == "Default":
                    log.info("[UNLOCK] Workstation unlocked; showing window.")
                    self.show_window()
                was_locked = locked
            except Exception:
                pass
            time.sleep(1.5)

    def rpc(self, request_json):
        try:
            data = json.loads(request_json)
        except Exception:
            return "{}"
        if not isinstance(data, dict):
            return "{}"
        response = self._handle_request(data)
        try:
            text = json.dumps(
                response,
                ensure_ascii=False,
                default=str,
            )
        except Exception:
            return "{}"
        if data.get("method") not in {
            "poll",
            "mini_events",
            "mini_state",
        }:
            log.info(
                f"[WEB RPC] {data.get('method')}: {len(text)} chars"
            )
        return text

    def _handle_request(self, data):
        request_id = data.get("id")
        method = str(data.get("method", ""))
        payload = data.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if method in {"bootstrap", "client_ready"}:
            log.info(f"[WEB BRIDGE] {method} requested.")
        try:
            if method == "window_action":
                result = self._window_action(payload)
            elif method == "mini_window":
                if self._controller is None:
                    raise ValueError("Мини-ассистент недоступен.")
                result = self._controller.handle_action(payload)
            elif method == "mini_open_main":
                if self._controller is None:
                    raise ValueError("Мини-ассистент недоступен.")
                result = self._controller.show_main()
            else:
                result = self._bridge.handle(
                    method, payload, consumer=self._consumer
                )
            response = {
                "type": "jarvis_response",
                "id": request_id,
                "ok": True,
                "data": result,
            }
        except Exception as error:
            log.info(
                f"[WEB BRIDGE] {method}: "
                f"{type(error).__name__}: {error}"
            )
            response = {
                "type": "jarvis_response",
                "id": request_id,
                "ok": False,
                "error": str(error),
            }
        if (
            method in {"bootstrap", "client_ready"}
            and not self._services_started
        ):
            threading.Timer(0.2, self._start_services).start()
        return response

    def _window_action(self, payload):
        import win32con
        import win32gui

        action = str(payload.get("action", ""))
        hwnd = _find_hwnd(title_contains=self._title_contains)
        if action == "hide" and hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        elif action == "minimize" and hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif action == "maximize" and hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif action == "restore" and hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
        elif action == "quit":
            self.quit_app()
        else:
            raise ValueError(
                f"Неизвестное действие окна: {action}"
            )
        return {"action": action}

    def hide_window(self):
        import win32con
        import win32gui

        hwnd = _find_hwnd(title_contains=self._title_contains)
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        return {"hidden": True}

    def show_window(self):
        import win32con
        import win32gui

        hwnd = _find_hwnd(title_contains=self._title_contains)
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
        return {"shown": True}

    def quit_app(self):
        self._quitting = True
        controller = self._controller
        if controller is not None:
            try:
                controller.shutdown(destroy=True)
            except Exception:
                pass
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass
        return {"closing": True}

    def _start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception:
            return
        hwnd = _find_hwnd(title_contains=self._title_contains)
        if not hwnd:
            return

        def _mini(action, *args):
            controller = self._controller
            if controller is None:
                return
            try:
                getattr(controller, action)(*args)
            except Exception as error:
                log.info(f"[TRAY] {action}: {error}")

        try:
            image = Image.new("RGB", (64, 64), "#03060d")
            draw = ImageDraw.Draw(image)
            draw.ellipse(
                (8, 8, 56, 56),
                outline="#2ee6ff",
                width=3,
            )
            draw.ellipse((22, 22, 42, 42), fill="#2ee6ff")
            menu = pystray.Menu(
                pystray.MenuItem(
                    "Мини-ассистент (Ctrl+Alt+S)",
                    lambda *_args: _mini("toggle"),
                ),
                pystray.MenuItem(
                    "Перевести экран",
                    lambda *_args: _mini("quick_action", "translate_screen"),
                ),
                pystray.MenuItem(
                    "Объяснить экран",
                    lambda *_args: _mini("quick_action", "explain_screen"),
                ),
                pystray.MenuItem(
                    "Показать JARVIS",
                    lambda *_args: self.show_window(),
                ),
                pystray.MenuItem(
                    "Скрыть JARVIS",
                    lambda *_args: self.hide_window(),
                ),
                pystray.MenuItem(
                    "Стоп",
                    lambda *_args: self._bridge.stop(),
                ),
                pystray.MenuItem(
                    "Выход",
                    lambda *_args: self.quit_app(),
                ),
            )
            self._tray = pystray.Icon(
                "JARVIS",
                image,
                "JARVIS",
                menu,
            )
            # run() блокирует поток и конфликтует с WinForms-циклом
            # pywebview (WinError 5 на Shell_NotifyIcon); detached
            # оставляет иконку в трее и возвращает управление.
            self._tray.run_detached()
        except Exception as error:
            log.info(f"[TRAY] {error}")

    def stop_tray(self):
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None


class MiniWindowController:
    """Управляет вторым окном: кнопка 64×64 ↔ панель 420×620."""

    def __init__(
        self,
        window,
        api,
        bridge,
        settings,
        main_api=None,
        smoke=False,
    ):
        from app import screen_capture

        self._screen_capture = screen_capture
        self._window = window
        self._api = api
        self._bridge = bridge
        self._main_api = main_api
        self._smoke = bool(smoke)
        self._settings = dict(settings or {})
        self._button_size = int(self._settings.get("button_size", 64))
        self._panel_width = int(self._settings.get("width", 420))
        self._panel_height = int(self._settings.get("height", 620))
        self._always_on_top = bool(
            self._settings.get("always_on_top", True)
        )
        self._opacity = float(self._settings.get("opacity", 1.0))
        self._hide_on_fullscreen = bool(
            self._settings.get("hide_on_fullscreen", True)
        )
        self._remember_position = bool(
            self._settings.get("remember_position", True)
        )
        self._show_on_start = bool(
            self._settings.get("show_on_start", False)
        )
        self._state_path = DATA_DIR / MINI_STATE_FILE
        self._lock = threading.RLock()
        self._hwnd = 0
        self._mode = "button"
        self._visible = False
        self._initialized = False
        self._hidden_by_user = not self._show_on_start
        self._hidden_by_fullscreen = False
        self._restore_mode = "button"
        self._hotkey_listener = None
        self._fullscreen_thread = None
        self._fullscreen_stop = threading.Event()
        self._save_timer = None
        saved = self._load_state()
        self._button_x, self._button_y = self._default_button_position()
        if self._remember_position and saved:
            self._button_x = int(saved.get("button_x", self._button_x))
            self._button_y = int(saved.get("button_y", self._button_y))
        self._button_x, self._button_y = self._clamp_point(
            self._button_x,
            self._button_y,
            self._button_size,
            self._button_size,
        )
        self._apply_settings_to_window()
        try:
            window.events.loaded += self._on_loaded
        except Exception:
            pass
        try:
            window.events.moved += self._on_moved
        except Exception:
            pass
        try:
            window.events.closed += self._on_closed
        except Exception:
            pass

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def start(self):
        self._start_hotkeys()
        threading.Thread(
            target=self._deferred_initialize,
            name="JARVIS-MiniInit",
            daemon=True,
        ).start()

    def _deferred_initialize(self):
        for _index in range(30):
            if self._initialized:
                return
            try:
                self.initialize()
            except Exception as error:
                log.info(f"[MINI] init: {type(error).__name__}: {error}")
            time.sleep(0.2)
        log.info("[MINI] Окно не инициализировано за 6 секунд.")

    def initialize(self):
        with self._lock:
            if self._initialized:
                return
            hwnd = self._get_hwnd(timeout=0.5)
            if not hwnd:
                return
            self._hwnd = hwnd
            self._apply_styles()
            self._mode = "button"
            self._set_button_geometry()
            self._set_button_region()
            self._initialized = True
        log.info(f"[MINI] Окно готово: hwnd={self._hwnd}")
        if self._show_on_start:
            self.show_button(focus=False)
        else:
            self.hide()
        self._start_fullscreen_watcher()

    def _on_loaded(self):
        self.initialize()

    def _on_moved(self):
        self._schedule_save()

    def _on_closed(self):
        self._visible = False

    def shutdown(self, destroy=False):
        self._save_state()
        self._stop_hotkeys()
        self._stop_fullscreen_watcher()
        try:
            self._screen_capture.set_no_activate(self._get_hwnd(), False)
            self._screen_capture.set_tool_window(self._get_hwnd(), False)
        except Exception:
            pass
        if destroy and self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # geometry
    # ------------------------------------------------------------------

    def _js_mode(self, mode):
        try:
            self._window.evaluate_js(
                "window.__miniSetMode && "
                f"window.__miniSetMode('{mode}');"
            )
        except Exception:
            pass

    def _get_hwnd(self, timeout=0.2):
        if self._hwnd:
            try:
                import win32gui

                if win32gui.IsWindow(self._hwnd):
                    return self._hwnd
            except Exception:
                pass
        self._hwnd = _find_hwnd(
            timeout=timeout,
            title_contains=MINI_TITLE,
        )
        return self._hwnd

    def _client_rect(self):
        hwnd = self._get_hwnd()
        if not hwnd:
            return None
        try:
            import win32gui

            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            return left, top, right, bottom
        except Exception:
            return None

    def _dpi_scale(self):
        try:
            import ctypes

            hwnd = self._get_hwnd()
            if hwnd:
                dpi = int(ctypes.windll.user32.GetDpiForWindow(hwnd))
            else:
                dpi = int(ctypes.windll.user32.GetDpiForSystem())
            return max(0.8, min(3.0, dpi / 96.0))
        except Exception:
            return 1.0

    def _scaled(self, value):
        return max(1, int(round(float(value) * self._dpi_scale())))

    def _set_window_rect(self, x, y, width, height, activate=False):
        hwnd = self._get_hwnd()
        if not hwnd:
            return False
        # pywebview 5.4 на DPI != 100% падает в window.move() с None
        # вместо координат, поэтому двигаем и меняем размер напрямую.
        # width/height — в CSS-пикселях; переводим в физические.
        try:
            import win32con
            import win32gui

            flags = win32con.SWP_NOACTIVATE
            insert_after = (
                win32con.HWND_TOPMOST if self._always_on_top else 0
            )
            physical_width = self._scaled(width)
            physical_height = self._scaled(height)
            win32gui.SetWindowPos(
                hwnd,
                insert_after,
                int(x),
                int(y),
                physical_width,
                physical_height,
                flags,
            )
            log.info(
                f"[MINI] SetWindowPos {x},{y} {width}x{height} -> "
                f"{win32gui.GetWindowRect(hwnd)}"
            )
            if activate:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
                win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception as error:
            log.info(f"[MINI] SetWindowPos: {error}")
            return False

    def _set_button_geometry(self):
        return self._set_window_rect(
            self._button_x,
            self._button_y,
            self._button_size,
            self._button_size,
        )

    def _set_panel_geometry(self, x, y):
        log.info(
            f"[MINI] panel geometry x={x} y={y} "
            f"w={self._panel_width} h={self._panel_height}"
        )
        return self._set_window_rect(
            x,
            y,
            self._panel_width,
            self._panel_height,
        )

    def _set_button_region(self):
        hwnd = self._get_hwnd()
        if hwnd:
            self._screen_capture.set_circular_region(
                hwnd,
                self._scaled(self._button_size),
            )

    def _clear_region(self):
        hwnd = self._get_hwnd()
        if hwnd:
            self._screen_capture.clear_window_region(hwnd)

    def _default_button_position(self):
        from app.screen_capture import get_primary_screen_rect

        _left, _top, width, height = get_primary_screen_rect()
        button_size = self._scaled(self._button_size)
        x = width - button_size - 24
        y = height - button_size - 72
        return max(0, x), max(0, y)

    @staticmethod
    def _clamp_point(x, y, width, height):
        from app.screen_capture import get_virtual_screen_rect

        left, top, screen_width, screen_height = get_virtual_screen_rect()
        x = max(left + 4, min(int(x), left + screen_width - width - 4))
        y = max(top + 4, min(int(y), top + screen_height - height - 4))
        return x, y

    def _panel_position(self):
        rect = self._client_rect()
        if rect:
            left, top = rect[0], rect[1]
        else:
            left, top = self._button_x, self._button_y
        button_size = self._scaled(self._button_size)
        panel_width = self._scaled(self._panel_width)
        panel_height = self._scaled(self._panel_height)
        x = left + button_size - panel_width
        y = top + button_size - panel_height
        return self._clamp_point(
            x,
            y,
            panel_width,
            panel_height,
        )

    # ------------------------------------------------------------------
    # visibility and modes
    # ------------------------------------------------------------------

    def show_button(self, focus=False):
        import win32con
        import win32gui

        self.initialize()
        hwnd = self._get_hwnd()
        if not hwnd:
            log.info("[MINI] show_button: hwnd не найден")
            return {"visible": False}
        log.info(f"[MINI] show_button hwnd={hwnd} focus={focus}")
        self._mode = "button"
        self._clear_region()
        self._set_button_geometry()
        self._set_button_region()
        self._screen_capture.set_tool_window(hwnd, True)
        self._screen_capture.set_topmost(hwnd, self._always_on_top)
        self._screen_capture.set_opacity(hwnd, self._opacity)
        self._screen_capture.set_no_activate(hwnd, not focus)
        win32gui.ShowWindow(
            hwnd,
            win32con.SW_SHOW if focus else win32con.SW_SHOWNOACTIVATE,
        )
        if focus:
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        self._visible = True
        self._hidden_by_user = False
        self._js_mode("button")
        self._schedule_save()
        return self.state()

    def expand(self):
        import win32con
        import win32gui

        self.initialize()
        if not self._visible:
            self.show_button(focus=False)
        rect = self._client_rect()
        if rect:
            self._button_x, self._button_y = rect[0], rect[1]
        x, y = self._panel_position()
        self._mode = "panel"
        self._clear_region()
        self._screen_capture.set_no_activate(self._get_hwnd(), False)
        self._screen_capture.set_tool_window(self._get_hwnd(), True)
        self._screen_capture.set_topmost(
            self._get_hwnd(), self._always_on_top
        )
        self._screen_capture.set_opacity(self._get_hwnd(), self._opacity)
        self._set_panel_geometry(x, y)
        try:
            win32gui.ShowWindow(self._get_hwnd(), win32con.SW_SHOW)
            win32gui.SetForegroundWindow(self._get_hwnd())
        except Exception:
            pass
        self._visible = True
        self._hidden_by_user = False
        self._schedule_save()
        self._js_mode("panel")
        try:
            self._window.evaluate_js(
                "window.__miniFocus && window.__miniFocus();"
            )
        except Exception:
            pass
        return self.state()

    def collapse(self):
        import win32con
        import win32gui

        if self._mode == "button":
            return self.state()
        rect = self._client_rect()
        if rect:
            panel_x, panel_y = rect[0], rect[1]
            panel_width = max(1, rect[2] - rect[0])
            panel_height = max(1, rect[3] - rect[1])
            button_size = self._scaled(self._button_size)
            button_x = panel_x + panel_width - button_size
            button_y = panel_y + panel_height - button_size
            self._button_x, self._button_y = self._clamp_point(
                button_x,
                button_y,
                button_size,
                button_size,
            )
        self._mode = "button"
        self._clear_region()
        self._set_button_geometry()
        self._set_button_region()
        self._screen_capture.set_no_activate(self._get_hwnd(), True)
        try:
            win32gui.ShowWindow(
                self._get_hwnd(), win32con.SW_SHOWNOACTIVATE
            )
        except Exception:
            pass
        self._visible = True
        self._js_mode("button")
        self._schedule_save()
        return self.state()

    def hide(self):
        import win32con
        import win32gui

        log.info("[MINI] hide")
        hwnd = self._get_hwnd()
        if hwnd:
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            except Exception:
                pass
        self._visible = False
        self._hidden_by_user = True
        self._schedule_save()
        return self.state()

    def toggle(self):
        log.info(
            f"[MINI] toggle visible={self._visible} mode={self._mode}"
        )
        if self._visible:
            return self.hide()
        return self.show_button(focus=False)

    def pin(self, enabled=None):
        self._always_on_top = (
            not self._always_on_top if enabled is None else bool(enabled)
        )
        self._screen_capture.set_topmost(
            self._get_hwnd(),
            self._always_on_top,
        )
        self._settings["always_on_top"] = self._always_on_top
        return self.state()

    def focus(self):
        hwnd = self._get_hwnd()
        if hwnd:
            try:
                import win32gui

                win32gui.ShowWindow(hwnd, 9)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        return self.state()

    def move_to(self, x, y):
        width = self._scaled(
            self._button_size
            if self._mode == "button"
            else self._panel_width
        )
        height = self._scaled(
            self._button_size
            if self._mode == "button"
            else self._panel_height
        )
        x, y = self._clamp_point(x, y, width, height)
        if self._mode == "button":
            self._button_x, self._button_y = x, y
        self._set_window_rect(x, y, width, height)
        self._schedule_save()
        return self.state()

    def handle_action(self, payload):
        action = str((payload or {}).get("action") or "").strip().lower()
        if action == "show":
            return self.show_button(focus=bool(payload.get("focus")))
        if action == "hide":
            return self.hide()
        if action == "toggle":
            return self.toggle()
        if action == "expand":
            return self.expand()
        if action == "collapse":
            return self.collapse()
        if action == "pin":
            return self.pin(payload.get("enabled"))
        if action == "focus":
            return self.focus()
        if action == "move":
            return self.move_to(
                payload.get("x", 0),
                payload.get("y", 0),
            )
        if action == "state":
            return self.state()
        raise ValueError(f"Неизвестное действие окна: {action}")

    def state(self):
        rect = self._client_rect()
        return {
            "visible": bool(self._visible),
            "mode": self._mode,
            "x": rect[0] if rect else self._button_x,
            "y": rect[1] if rect else self._button_y,
            "width": (rect[2] - rect[0]) if rect else self._button_size,
            "height": (rect[3] - rect[1]) if rect else self._button_size,
            "always_on_top": self._always_on_top,
        }

    def show_main(self):
        if self._main_api is not None:
            return self._main_api.show_window()
        hwnd = _find_hwnd(title_contains=MAIN_TITLE)
        if hwnd:
            try:
                import win32gui

                win32gui.ShowWindow(hwnd, 9)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        return {"shown": bool(hwnd)}

    # ------------------------------------------------------------------
    # quick actions, capture, hotkeys, fullscreen
    # ------------------------------------------------------------------

    def quick_action(self, action, options=None):
        self.expand()
        try:
            return self._bridge.handle(
                "mini_action",
                {
                    "action": str(action),
                    "options": options if isinstance(options, dict) else {},
                },
                consumer="mini",
            )
        except Exception as error:
            log.info(f"[MINI] quick_action: {error}")
            return {"ok": False, "error": str(error)}

    @contextmanager
    def hidden_for_capture(self):
        hwnd = self._get_hwnd()
        visible = False
        if hwnd:
            try:
                import win32gui

                visible = bool(win32gui.IsWindowVisible(hwnd))
            except Exception:
                visible = self._visible
        if visible and hwnd:
            try:
                import win32con
                import win32gui

                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
                time.sleep(0.12)
            except Exception:
                pass
        try:
            yield
        finally:
            if visible and hwnd:
                try:
                    import win32con
                    import win32gui

                    win32gui.ShowWindow(
                        hwnd, win32con.SW_SHOWNOACTIVATE
                    )
                    self._visible = True
                except Exception:
                    pass

    def after_job(self, job):
        if not self._visible or self._mode != "panel":
            return
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        try:
            import win32gui

            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def _apply_settings_to_window(self):
        if not self._window:
            return
        self._panel_width = int(self._settings.get("width", 420))
        self._panel_height = int(self._settings.get("height", 620))
        self._button_size = int(self._settings.get("button_size", 64))
        self._opacity = float(self._settings.get("opacity", 1.0))
        self._always_on_top = bool(
            self._settings.get("always_on_top", True)
        )
        self._hide_on_fullscreen = bool(
            self._settings.get("hide_on_fullscreen", True)
        )

    def _apply_styles(self):
        hwnd = self._get_hwnd()
        if not hwnd:
            return
        self._screen_capture.set_tool_window(hwnd, True)
        self._screen_capture.set_topmost(hwnd, self._always_on_top)
        self._screen_capture.set_opacity(hwnd, self._opacity)
        self._screen_capture.set_no_activate(hwnd, True)

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _load_state(self):
        try:
            if not self._state_path.exists():
                return {}
            data = json.loads(
                self._state_path.read_text(encoding="utf-8")
            )
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _schedule_save(self):
        if not self._remember_position:
            return
        with self._lock:
            if self._save_timer is not None:
                try:
                    self._save_timer.cancel()
                except Exception:
                    pass
            self._save_timer = threading.Timer(0.5, self._save_state)
            self._save_timer.daemon = True
            self._save_timer.start()

    def _save_state(self):
        if not self._remember_position:
            return
        rect = self._client_rect()
        data = {
            "mode": self._mode,
            "button_x": rect[0] if rect and self._mode == "button" else self._button_x,
            "button_y": rect[1] if rect and self._mode == "button" else self._button_y,
            "panel_x": rect[0] if rect and self._mode == "panel" else None,
            "panel_y": rect[1] if rect and self._mode == "panel" else None,
        }
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # hotkeys
    # ------------------------------------------------------------------

    def _hotkey_map(self):
        settings = self._settings
        mapping = {}
        for key, action in (
            ("hotkey", "toggle"),
            ("hotkey_translate", "translate_screen"),
            ("hotkey_explain", "explain_screen"),
            ("hotkey_page", "read_page"),
        ):
            value = str(settings.get(key) or "").strip()
            if value:
                mapping[value] = action
        return mapping

    def _start_hotkeys(self):
        if self._hotkey_listener is not None:
            return
        try:
            from pynput import keyboard
        except Exception as error:
            log.info(f"[MINI] Горячие клавиши недоступны: {error}")
            return
        handlers = {}

        def toggle():
            self.toggle()

        def translate_screen():
            self.quick_action("translate_screen")

        def explain_screen():
            self.quick_action("explain_screen")

        def read_page():
            self.quick_action("read_page")

        callbacks = {
            "toggle": toggle,
            "translate_screen": translate_screen,
            "explain_screen": explain_screen,
            "read_page": read_page,
        }
        for combination, action in self._hotkey_map().items():
            callback = callbacks.get(action)
            if callback is not None:
                handlers[combination] = callback
        if not handlers:
            return
        try:
            listener = keyboard.GlobalHotKeys(handlers)
            listener.daemon = True
            listener.start()
            self._hotkey_listener = listener
            log.info(
                "[MINI] Горячие клавиши: "
                + ", ".join(sorted(handlers))
            )
        except Exception as error:
            log.info(f"[MINI] Не удалось включить горячие клавиши: {error}")

    def _stop_hotkeys(self):
        listener = self._hotkey_listener
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        self._hotkey_listener = None

    # ------------------------------------------------------------------
    # fullscreen auto-hide
    # ------------------------------------------------------------------

    def _start_fullscreen_watcher(self):
        if not self._hide_on_fullscreen:
            return
        if self._fullscreen_thread is not None:
            return
        self._fullscreen_stop.clear()
        self._fullscreen_thread = threading.Thread(
            target=self._fullscreen_loop,
            name="JARVIS-MiniFullscreen",
            daemon=True,
        )
        self._fullscreen_thread.start()

    def _stop_fullscreen_watcher(self):
        self._fullscreen_stop.set()
        thread = self._fullscreen_thread
        if thread is not None:
            thread.join(timeout=1.0)
        self._fullscreen_thread = None

    def _fullscreen_loop(self):
        from app.foreground_watch import window_covers_monitor

        while not self._fullscreen_stop.wait(0.8):
            try:
                import win32gui

                hwnd = int(win32gui.GetForegroundWindow() or 0)
                if not hwnd:
                    continue
                if hwnd == self._get_hwnd():
                    continue
                fullscreen = window_covers_monitor(hwnd)
                if fullscreen and self._visible:
                    self._restore_mode = self._mode
                    self._hide_for_fullscreen()
                elif not fullscreen and self._hidden_by_fullscreen:
                    self._hidden_by_fullscreen = False
                    if self._restore_mode == "panel":
                        self.expand()
                    else:
                        self.show_button(focus=False)
            except Exception:
                continue

    def _hide_for_fullscreen(self):
        try:
            import win32con
            import win32gui

            win32gui.ShowWindow(self._get_hwnd(), win32con.SW_HIDE)
        except Exception:
            pass
        self._visible = False
        self._hidden_by_fullscreen = True


def _acquire_single_instance():
    """Return a mutex handle if this is the only JARVIS instance, else None."""
    try:
        import win32api
        import win32con
        import win32event

        mutex = win32event.CreateMutex(None, False, "Local\\JARVIS-SingleInstance")
        if win32api.GetLastError() == win32con.ERROR_ALREADY_EXISTS:
            return None
        return mutex
    except Exception:
        return True


def _prepare_gui():
    try:
        import pythonnet

        runtime_config = DATA_DIR / "dotnet.runtimeconfig.json"
        if not runtime_config.exists():
            runtime_config.write_text(
                json.dumps(
                    {
                        "runtimeOptions": {
                            "tfm": "net10.0",
                            "frameworks": [
                                {
                                    "name": "Microsoft.NETCore.App",
                                    "version": "10.0.0",
                                },
                                {
                                    "name": "Microsoft.WindowsDesktop.App",
                                    "version": "10.0.0",
                                },
                            ],
                        }
                    }
                ),
                encoding="utf-8",
            )
        pythonnet.load(
            "coreclr",
            runtime_config=str(runtime_config),
        )
    except Exception:
        pass


def run_web_ui(bridge, smoke=False, debug=False):
    """Открывает WebView2-окно JARVIS на переданном UiBridge.

    Используется и обычным launcher_web.main(), и launcher_remote
    в режиме --hud, чтобы окно на ПК и мобильный клиент делили
    один backend и видели одни и те же события.
    """

    _prepare_gui()
    # Профиль WebView2 — это кэш браузера, а не данные проекта: держим
    # его в %LOCALAPPDATA%, чтобы чистка/пересборка каталога не ломала
    # вход и не засоряла data/ сотнями мегабайт.
    local_appdata = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local"
    )
    profile = "webview2-debug" if debug else "webview2"
    candidates = (
        os.path.join(local_appdata, "JARVIS", profile),
        str(DATA_DIR / profile),
        os.path.join(os.environ.get("TEMP", ""), "JARVIS", profile),
    )
    for cache in candidates:
        try:
            os.makedirs(cache, exist_ok=True)
        except OSError as error:
            # Антивирус/политика могут запретить запись в профиль —
            # пробуем следующий каталог, а не падаем на старте.
            log.info(
                f"[WEB LAUNCHER] Кэш WebView2 недоступен: {cache}: "
                f"{type(error).__name__}: {error}"
            )
            continue
        os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", cache)
        break

    try:
        import webview
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] WebView2 недоступен: "
            f"{type(error).__name__}: {error}"
        )
        from launcher import run_tk

        return run_tk()

    ui_file = resource_path("ui", "index.html")
    if not ui_file.exists():
        log.info("[WEB LAUNCHER] ui/index.html не найден.")
        from launcher import run_tk

        return run_tk()

    width, height, x, y = _window_geometry()
    api = JarvisBridgeApi(
        bridge,
        smoke=smoke,
        consumer="desktop",
        title_contains=MAIN_TITLE,
        is_main=True,
    )

    try:
        window = webview.create_window(
            "J.A.R.V.I.S. — Just A Rather Very Intelligent System",
            ui_file.as_uri(),
            js_api=api,
            width=width,
            height=height,
            min_size=(1000, 640),
        )
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] Ошибка окна: "
            f"{type(error).__name__}: {error}"
        )
        bridge.shutdown()
        from launcher import run_tk

        return run_tk()

    api._attach_window(window)

    mini_controller = None
    mini_settings = {}
    try:
        from app import config as config_module

        mini_settings = config_module.get_screen_assistant_config(
            config_module.read_config_file()
        )
        mini_file = resource_path("ui", "mini.html")
        if mini_settings.get("enabled", True) and mini_file.exists():
            from app.screen_capture import get_primary_screen_rect

            button_size = int(mini_settings.get("button_size", 64))
            _left, _top, screen_width, screen_height = (
                get_primary_screen_rect()
            )
            button_x = screen_width - button_size - 24
            button_y = screen_height - button_size - 72
            try:
                state_file = DATA_DIR / MINI_STATE_FILE
                if state_file.exists():
                    saved = json.loads(
                        state_file.read_text(encoding="utf-8")
                    )
                    if isinstance(saved, dict):
                        button_x = int(
                            saved.get("button_x", button_x)
                        )
                        button_y = int(
                            saved.get("button_y", button_y)
                        )
            except Exception:
                pass
            mini_api = JarvisBridgeApi(
                bridge,
                smoke=smoke,
                consumer="mini",
                title_contains=MINI_TITLE,
                is_main=False,
            )
            mini_window = webview.create_window(
                MINI_TITLE,
                mini_file.as_uri(),
                js_api=mini_api,
                width=button_size,
                height=button_size,
                x=max(0, button_x),
                y=max(0, button_y),
                frameless=True,
                easy_drag=False,
                on_top=bool(mini_settings.get("always_on_top", True)),
                hidden=False,
                focus=False,
                resizable=True,
                min_size=(button_size, button_size),
                background_color="#070b12",
                confirm_close=False,
            )
            mini_controller = MiniWindowController(
                mini_window,
                mini_api,
                bridge,
                mini_settings,
                main_api=api,
                smoke=smoke,
            )
            mini_api._controller = mini_controller
            api._controller = mini_controller
            mini_api._attach_window(mini_window)
            mini_controller.start()
            try:
                from app.screen_assistant import get_screen_assistant

                get_screen_assistant().set_window_controller(
                    mini_controller
                )
            except Exception:
                pass
            try:
                from app.foreground_watch import (
                    start_foreground_watcher,
                )

                start_foreground_watcher()
            except Exception as error:
                log.info(f"[MINI] foreground watcher: {error}")
            log.info("[MINI] Мини-ассистент создан.")
    except Exception as error:
        log.info(
            f"[MINI] Не удалось создать мини-ассистент: "
            f"{type(error).__name__}: {error}"
        )

    try:
        webview.start(private_mode=False)
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] Ошибка GUI: "
            f"{type(error).__name__}: {error}"
        )
        api.stop_tray()
        from launcher import run_tk

        return run_tk()
    finally:
        if mini_controller is not None:
            try:
                mini_controller.shutdown()
            except Exception:
                pass
        try:
            from app.foreground_watch import stop_foreground_watcher

            stop_foreground_watcher()
        except Exception:
            pass
        try:
            from app.screen_assistant import get_screen_assistant

            get_screen_assistant().set_window_controller(None)
        except Exception:
            pass
        bridge.shutdown()
        api.stop_tray()

    return 0


def _start_remote_server(bridge):
    """Поднимает remote-сервер, чтобы телефон работал при запуске ПК-приложения.

    Отключается через ``remote.auto_start: false`` в config.json.
    """
    try:
        from app import config as config_module
        from app.remote_server import RemoteServer, write_status

        config = config_module.read_config_file()
        remote = config.get("remote")
        remote = remote if isinstance(remote, dict) else {}
        if remote.get("auto_start", True) is False:
            log.info("[REMOTE] Автозапуск отключён (remote.auto_start=false).")
            return None
        host = str(remote.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        server = RemoteServer(bridge, host=host)
        server.start()
        write_status(server)
        log.info("[REMOTE] Сервер для телефона запущен: %s", server.url)
        lan = server.lan_url
        if lan:
            log.info("[REMOTE] Для телефона в той же Wi-Fi: %s", lan)
        return server
    except Exception as error:
        log.info(
            f"[REMOTE] Не удалось запустить сервер: "
            f"{type(error).__name__}: {error}"
        )
        return None


def _start_auto_tunnel(remote_server):
    """Поднимает cloudflared и rendezvous, если включено в config.json.

    ``remote.auto_tunnel`` — автоподъём туннеля при старте JARVIS;
    ``remote.rendezvous`` — публикация адреса для телефона.
    """
    if remote_server is None:
        return None
    try:
        from app.tunnel import start_auto_tunnel

        manager = start_auto_tunnel()
        if manager is not None:
            log.info("[TUNNEL] Автоподъём туннеля активен.")
        return manager
    except Exception as error:
        log.info(
            f"[TUNNEL] Автоподъём не удался: "
            f"{type(error).__name__}: {error}"
        )
        return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    smoke = "--smoke" in argv
    debug = "--debug" in argv

    mutex = _acquire_single_instance()
    if mutex is None:
        log.info("[WEB LAUNCHER] JARVIS is already running; exiting.")
        return 0
    if debug:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            "--remote-debugging-port=9222"
        )

    ensure_runtime_dirs()
    _enable_dpi_awareness()

    from app.ui_bridge import UiBridge

    try:
        import webview  # noqa: F401
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] WebView2 недоступен: "
            f"{type(error).__name__}: {error}"
        )
        from launcher import run_tk

        return run_tk()

    bridge = UiBridge()
    remote_server = _start_remote_server(bridge)
    if remote_server is not None:
        bridge.attach_remote(remote_server)
    tunnel_manager = _start_auto_tunnel(remote_server)
    try:
        return run_web_ui(bridge, smoke=smoke, debug=debug)
    finally:
        if tunnel_manager is not None:
            tunnel_manager.stop()
        if remote_server is not None:
            remote_server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
