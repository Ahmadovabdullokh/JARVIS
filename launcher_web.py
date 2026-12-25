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
            # Скрытые окна тоже нужны: HUD можно спрятать в трей,
            # а mini создаётся hidden и инициализируется из фонового
            # потока. Фильтруем только по PID и заголовку.
            if not win32gui.IsWindow(hwnd):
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


def _find_any_hwnd(title_contains=None, timeout=1.0):
    """Ищет окно любого процесса по заголовку (для second-instance)."""

    import win32gui

    needle = str(title_contains or "").strip().lower()
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def _cb(hwnd, _param, _found=found):
            if not win32gui.IsWindow(hwnd):
                return
            title = str(win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            if needle and needle not in title.lower():
                return
            _found.append(hwnd)

        win32gui.EnumWindows(_cb, None)
        if found:
            return found[0]
        time.sleep(0.05)
    return 0


def _activate_existing_instance():
    """Показывает уже запущенный JARVIS вместо второго экземпляра."""

    import win32con
    import win32gui

    for title in (MAIN_TITLE, MINI_TITLE):
        hwnd = _find_any_hwnd(title, timeout=1.0)
        if not hwnd:
            continue
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        except Exception:
            pass
        # SetForegroundWindow может быть запрещён политикой Windows,
        # но окно уже показано — второй экземпляр всё равно не нужен.
        try:
            win32gui.BringWindowToTop(hwnd)
        except Exception:
            pass
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        return True
    return False


MAIN_TITLE = "J.A.R.V.I.S."
MINI_TITLE = "JARVIS MINI"
MINI_STATE_FILE = "mini_assistant.json"


def _mini_hotkey_map(settings):
    """Горячие клавиши мини-ассистента из настроек."""

    mapping = {}
    for key, action in (
        ("hotkey", "toggle"),
        ("hotkey_translate", "translate_screen"),
        ("hotkey_explain", "explain_screen"),
        ("hotkey_page", "read_page"),
    ):
        value = str((settings or {}).get(key) or "").strip()
        if value:
            mapping[value] = action
    return mapping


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
        self._mini_manager = None
        self._on_quit = None
        self._quit_timer = None

    def _attach_window(self, window):
        self._window = window
        try:
            window.events.loaded += self._on_loaded
        except Exception:
            pass
        if self._is_main:
            try:
                window.events.closing += self._on_main_closing
            except Exception:
                pass
            try:
                window.events.closed += self._on_main_closed
            except Exception:
                pass

    def _on_loaded(self):
        if not self._is_main:
            if self._controller is not None:
                self._controller.initialize()
            return
        self._start_runtime()
        # Мини-окно теперь не создаётся на старте. Здесь только
        # регистрируем горячие клавиши; само окно появится при
        # первом Ctrl+Alt+S / действии из трея.
        manager = self._mini_manager
        if manager is not None:
            try:
                manager.start()
            except Exception as error:
                log.info(
                    f"[MINI] Не удалось включить горячие клавиши: "
                    f"{type(error).__name__}: {error}"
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

    def _mini_target(self):
        """Менеджер (пересоздаёт окно) или уже готовый контроллер."""

        if self._mini_manager is not None:
            return self._mini_manager
        if self._controller is not None:
            return self._controller
        raise ValueError("Мини-ассистент недоступен.")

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
                result = self._mini_target().handle_action(payload)
            elif method == "mini_open_main":
                result = self._mini_target().show_main()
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

    def _on_main_closed(self):
        if self._quitting:
            return
        log.info("[WEB LAUNCHER] Главное окно закрыто; завершаю JARVIS.")
        self.quit_app()

    def _on_main_closing(self, window=None):
        """Не закрывает процесс, пока экранный шахматный агент играет.

        PyWebView вызывает ``closing`` до уничтожения окна; возврат False
        отменяет закрытие. Главное окно прячется, а JARVIS остаётся в трее,
        чтобы фоновая шахматная сессия не погибла вместе с GUI-процессом.
        """

        if self._quitting:
            return True
        try:
            from app import chess_bot

            chess = chess_bot.session_status()
        except Exception:
            return True
        if not chess.get("running"):
            return True

        log.info(
            "[WEB LAUNCHER] Шахматный агент ещё играет; "
            "скрываю главное окно, JARVIS остаётся в трее."
        )
        try:
            # Прячем напрямую через Win32: Window.hide() из события
            # closing может заблокироваться, ожидая этот же GUI-поток.
            self.hide_window()
        except Exception as error:
            log.info(f"[WEB LAUNCHER] Не удалось скрыть HUD: {error}")
        try:
            from app.main import announce

            announce(
                "Шахматный агент продолжает партию в фоне. "
                "JARVIS скрыт в трее; скажите «стоп шахматы», "
                "чтобы остановить игру."
            )
        except Exception:
            pass
        return False

    def _arm_force_exit(self, timeout=10.0):
        if self._quit_timer is not None:
            return
        timer = threading.Timer(timeout, self._force_exit)
        timer.daemon = True
        self._quit_timer = timer
        timer.start()

    def _force_exit(self):
        try:
            log.info(
                "[WEB LAUNCHER] GUI не завершился за 10 с — "
                "принудительный выход."
            )
        except Exception:
            pass
        # Не оставляем cloudflared сиротой, если GUI завис.
        try:
            from app.tunnel import kill_tracked_tunnel

            kill_tracked_tunnel()
        except Exception:
            pass
        os._exit(0)

    def quit_app(self):
        if self._quitting:
            return {"closing": True}
        try:
            from app import chess_bot

            if chess_bot.session_status().get("running"):
                log.info(
                    "[WEB LAUNCHER] Останавливаю шахматную партию "
                    "перед выходом."
                )
                chess_bot.stop_session()
        except Exception:
            pass
        self._quitting = True
        log.info("[WEB LAUNCHER] Завершение JARVIS.")
        # Страховка: если pywebview зависнет на destroy(), процесс
        # всё равно не останется в фоне.
        self._arm_force_exit()

        # stop() из callback-потока pystray может заблокироваться на
        # join самого себя, поэтому гасим иконку отдельным потоком.
        threading.Thread(
            target=self.stop_tray,
            name="JARVIS-TrayStop",
            daemon=True,
        ).start()

        manager = self._mini_manager
        if manager is not None:
            try:
                manager.shutdown()
            except Exception:
                pass
        elif self._controller is not None:
            try:
                self._controller.shutdown(destroy=True)
            except Exception:
                pass

        # Закрываем все окна, а не только главное: иначе скрытое
        # mini-окно удержит webview.start() и backend продолжит жить.
        try:
            import webview

            for window in list(webview.windows):
                try:
                    window.destroy()
                except Exception:
                    pass
        except Exception:
            pass

        on_quit = self._on_quit
        if on_quit is not None:
            try:
                on_quit()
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
            target = self._mini_manager or self._controller
            if target is None:
                return
            try:
                getattr(target, action)(*args)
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
        tray = self._tray
        self._tray = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass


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

    def start(self, register_hotkeys=True):
        # При ленивом создании горячие клавиши уже держит
        # MiniWindowManager, чтобы не регистрировать их дважды.
        if register_hotkeys:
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
        return _mini_hotkey_map(self._settings)

    def _start_hotkeys(self):
        if self._hotkey_listener is not None:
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
            from app.hotkeys import HotkeyListener

            listener = HotkeyListener(handlers)
            if not listener.start():
                return
            self._hotkey_listener = listener
            log.info(
                "[MINI] Горячие клавиши: "
                + ", ".join(sorted(listener.combinations))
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


class MiniWindowManager:
    """Лениво создаёт мини-ассистент и держит его горячие клавиши.

    На слабом ноутбуке второе окно WebView2 не должно жить с самого
    старта: оно нужно только когда пользователь нажал Ctrl+Alt+S,
    выбрал пункт в трее или мини-панель уже была открыта.
    """

    def __init__(self, bridge, settings, main_api=None, smoke=False):
        self._bridge = bridge
        self._settings = dict(settings or {})
        self._main_api = main_api
        self._smoke = bool(smoke)
        self._lock = threading.RLock()
        self._controller = None
        self._hotkey_listener = None

    @property
    def controller(self):
        return self._controller

    def start(self):
        if not self._settings.get("enabled", True):
            log.info("[MINI] Отключён в настройках.")
            return
        self._start_hotkeys()

    def ensure(self):
        """Возвращает контроллер, создавая окно при первом вызове."""

        with self._lock:
            if self._controller is not None:
                # Если окно закрыли через Alt+F4, старый контроллер
                # уже бесполезен — пересоздаём.
                try:
                    if self._controller._get_hwnd(timeout=0.1):
                        return self._controller
                except Exception:
                    pass
                try:
                    self._controller.shutdown()
                except Exception:
                    pass
                self._controller = None
            if not self._settings.get("enabled", True):
                raise ValueError("Мини-ассистент отключён в настройках.")

            try:
                import webview
            except Exception as error:
                raise ValueError(
                    f"WebView2 недоступен: {type(error).__name__}: {error}"
                ) from error

            # create_window после start() работает только когда
            # GUI-цикл уже инициализирован.
            if not getattr(webview, "guilib", None):
                raise ValueError("Окно JARVIS ещё не готово.")

            mini_file = resource_path("ui", "mini.html")
            if not mini_file.exists():
                raise ValueError("ui/mini.html не найден.")
            from app.screen_capture import get_primary_screen_rect

            button_size = int(self._settings.get("button_size", 64))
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
                        button_x = int(saved.get("button_x", button_x))
                        button_y = int(saved.get("button_y", button_y))
            except Exception:
                pass

            mini_api = JarvisBridgeApi(
                self._bridge,
                smoke=self._smoke,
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
                on_top=bool(self._settings.get("always_on_top", True)),
                hidden=True,
                focus=False,
                resizable=True,
                min_size=(button_size, button_size),
                background_color="#070b12",
                confirm_close=False,
            )
            controller = MiniWindowController(
                mini_window,
                mini_api,
                self._bridge,
                self._settings,
                main_api=self._main_api,
                smoke=self._smoke,
            )
            mini_api._controller = controller
            mini_api._mini_manager = self
            if self._main_api is not None:
                self._main_api._controller = controller
            mini_api._attach_window(mini_window)
            controller.start(register_hotkeys=False)
            self._controller = controller
            try:
                from app.screen_assistant import get_screen_assistant

                get_screen_assistant().set_window_controller(controller)
            except Exception:
                pass
            try:
                from app.foreground_watch import start_foreground_watcher

                start_foreground_watcher()
            except Exception as error:
                log.info(f"[MINI] foreground watcher: {error}")
            log.info("[MINI] Мини-ассистент создан по требованию.")
            return controller

    def toggle(self):
        return self.ensure().toggle()

    def quick_action(self, action, options=None):
        return self.ensure().quick_action(action, options)

    def handle_action(self, payload):
        return self.ensure().handle_action(payload)

    def show_main(self):
        if self._main_api is not None:
            return self._main_api.show_window()
        return self.ensure().show_main()

    def _start_hotkeys(self):
        if self._hotkey_listener is not None:
            return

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
        handlers = {}
        for combination, action in _mini_hotkey_map(self._settings).items():
            callback = callbacks.get(action)
            if callback is not None:
                handlers[combination] = callback
        if not handlers:
            return
        try:
            from app.hotkeys import HotkeyListener

            listener = HotkeyListener(handlers)
            if not listener.start():
                return
            self._hotkey_listener = listener
            log.info(
                "[MINI] Горячие клавиши: "
                + ", ".join(sorted(listener.combinations))
            )
        except Exception as error:
            log.info(f"[MINI] Не удалось включить горячие клавиши: {error}")

    def _stop_hotkeys(self):
        listener = self._hotkey_listener
        self._hotkey_listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass

    def shutdown(self):
        self._stop_hotkeys()
        with self._lock:
            controller = self._controller
            self._controller = None
        if self._main_api is not None:
            try:
                self._main_api._controller = None
            except Exception:
                pass
        if controller is not None:
            try:
                controller.shutdown(destroy=True)
            except Exception:
                pass


_INSTANCE_MUTEX = None
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance():
    """Return a mutex handle if this is the only JARVIS instance, else None."""

    global _INSTANCE_MUTEX
    try:
        import win32api
        import win32event

        mutex = win32event.CreateMutex(
            None,
            False,
            "Local\\JARVIS-SingleInstance",
        )
        # В pywin32 нет win32con.ERROR_ALREADY_EXISTS — именно из-за
        # этого мьютекс раньше не работал и запускались две копии.
        if win32api.GetLastError() == _ERROR_ALREADY_EXISTS:
            try:
                win32api.CloseHandle(mutex)
            except Exception:
                pass
            return None
        _INSTANCE_MUTEX = mutex
        return mutex
    except Exception:
        # Fallback без pywin32: ctypes всегда доступен на Windows.
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CreateMutexW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_bool,
                ctypes.c_wchar_p,
            ]
            handle = kernel32.CreateMutexW(
                None,
                False,
                "Local\\JARVIS-SingleInstance",
            )
            if not handle:
                return True
            if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return None
            _INSTANCE_MUTEX = handle
            return handle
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
        log.info("[WEB LAUNCHER] .NET CoreCLR загружен.")

        # pywebview 5.4 кладёт рядом с собой net462-сборки WebView2.
        # Под CoreCLR они дают E_UNEXPECTED при создании контроллера.
        # Подставляем netcoreapp3.0-сборки той же версии.
        try:
            import webview.util as webview_util

            netcore_dir = resource_path(
                "packaging",
                "webview2-netcore",
            )
            original_interop = webview_util.interop_dll_path

            def _interop_dll_path(dll_name):
                candidate = netcore_dir / dll_name
                if candidate.exists():
                    return str(candidate)
                return original_interop(dll_name)

            webview_util.interop_dll_path = _interop_dll_path
            edge = sys.modules.get("webview.platforms.edgechromium")
            if edge is not None:
                edge.interop_dll_path = _interop_dll_path
            log.info(
                "[WEB LAUNCHER] WebView2: подключены netcore-сборки."
            )
            # Загружаем backend заранее, чтобы точно знать, какая
            # сборка WebView2 реально используется.
            import webview.platforms.edgechromium as edge_module  # noqa: F401
            from Microsoft.Web.WebView2.Core import (
                CoreWebView2Environment,
            )
            from System.Reflection import Assembly

            log.info(
                "[WEB LAUNCHER] WebView2 assembly: %s",
                Assembly.GetAssembly(CoreWebView2Environment).Location,
            )
        except Exception as error:
            log.info(
                f"[WEB LAUNCHER] WebView2 netcore-сборки: "
                f"{type(error).__name__}: {error}"
            )
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] .NET CoreCLR не загрузился: "
            f"{type(error).__name__}: {error}"
        )


def run_web_ui(bridge, smoke=False, debug=False, on_quit=None):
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
        # Профиль рядом с data/ — предсказуемо доступен и для
        # исходников, и для one-dir сборки. %LOCALAPPDATA% оставляем
        # запасным: в песочницах/политиках он может быть недоступен.
        str(DATA_DIR / profile),
        os.path.join(local_appdata, "JARVIS", profile),
        os.path.join(os.environ.get("TEMP", ""), "JARVIS", profile),
    )
    storage_path = None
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
        storage_path = cache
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
    api._on_quit = on_quit

    # Mini больше не создаётся на старте: только менеджер горячих
    # клавиш. Само окно появится при первом вызове.
    mini_manager = None
    try:
        from app import config as config_module

        mini_settings = config_module.get_screen_assistant_config(
            config_module.read_config_file()
        )
        if mini_settings.get("enabled", True):
            mini_manager = MiniWindowManager(
                bridge,
                mini_settings,
                main_api=api,
                smoke=smoke,
            )
            api._mini_manager = mini_manager
        else:
            log.info("[MINI] Отключён в настройках.")
    except Exception as error:
        log.info(
            f"[MINI] Не удалось подготовить мини-ассистент: "
            f"{type(error).__name__}: {error}"
        )

    try:
        webview.start(
            private_mode=False,
            storage_path=storage_path,
        )
    except Exception as error:
        log.info(
            f"[WEB LAUNCHER] Ошибка GUI: "
            f"{type(error).__name__}: {error}"
        )
        api.stop_tray()
        from launcher import run_tk

        return run_tk()
    finally:
        if mini_manager is not None:
            try:
                mini_manager.shutdown()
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
        # Backend мог не дойти до своего finally, если его убили
        # вместе с процессом. Guard идемпотентен.
        try:
            from app import proxy

            proxy.stop_guard()
        except Exception:
            pass

    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    smoke = "--smoke" in argv
    debug = "--debug" in argv

    mutex = _acquire_single_instance()
    if mutex is None:
        log.info("[WEB LAUNCHER] JARVIS is already running; activating.")
        if not _activate_existing_instance():
            log.info("[WEB LAUNCHER] Существующее окно не найдено.")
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
    from app.remote_manager import RemoteManager

    remote_manager = RemoteManager(bridge)
    bridge.attach_remote_manager(remote_manager)
    remote_manager.start_if_configured()
    try:
        return run_web_ui(
            bridge,
            smoke=smoke,
            debug=debug,
            on_quit=remote_manager.stop,
        )
    finally:
        remote_manager.stop()


if __name__ == "__main__":
    raise SystemExit(main())
