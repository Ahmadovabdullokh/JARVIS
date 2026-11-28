"""Запись и воспроизведение действий пользователя.

JARVIS записывает движения мыши, клики, прокрутку и клавиши в JSON,
а затем может повторить сценарий с той же скоростью. Это основа
«покажи один раз — дальше я сам»: записанное действие можно вызвать
голосом, по расписанию или из планировщика.

Запись опциональна и ограничена по времени (3 минуты), чтобы
случайно не писать весь день.
"""

import json
import re
import threading
import time
from pathlib import Path

from app.logging import get_logger
from app.paths import DATA_DIR

log = get_logger(__name__)

RECORDINGS_DIR = DATA_DIR / "recordings"
MAX_RECORD_SECONDS = 180.0
MOVE_INTERVAL = 0.03
MOVE_DISTANCE = 4


def _slug(name):
    text = re.sub(r"[^\w\-]+", "_", str(name or "").strip(), flags=re.UNICODE)
    text = text.strip("_")
    return text[:64] or "recording"


def _key_to_text(key):
    char = getattr(key, "char", None)
    if char:
        return char
    text = str(key)
    if text.startswith("Key."):
        return text
    return text


def _text_to_key(text):
    from pynput.keyboard import Key, KeyCode

    value = str(text or "")
    if value.startswith("Key."):
        name = value[4:]
        return getattr(Key, name)
    if len(value) == 1:
        return KeyCode.from_char(value)
    return KeyCode.from_char(value[:1] or " ")


class Recorder:

    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else RECORDINGS_DIR
        self._lock = threading.RLock()
        self._recording = False
        self._events = []
        self._started = 0.0
        self._name = ""
        self._mouse_listener = None
        self._keyboard_listener = None
        self._stop = threading.Event()
        self._replaying = False
        self._replay_thread = None
        self._last_move = (0.0, 0, 0)

    # ------------------------------------------------------------------
    # Запись
    # ------------------------------------------------------------------

    def start(self, name=""):
        with self._lock:
            if self._recording:
                raise RuntimeError("Запись уже идёт.")
            from pynput import keyboard, mouse

            self._name = str(name or "").strip() or time.strftime(
                "recording_%Y%m%d_%H%M%S"
            )
            self._events = []
            self._started = time.monotonic()
            self._last_move = (0.0, 0, 0)
            self._recording = True
            self._stop.clear()

            def on_move(x, y):
                now = time.monotonic()
                last_at, last_x, last_y = self._last_move
                if (
                    now - last_at < MOVE_INTERVAL
                    and abs(x - last_x) < MOVE_DISTANCE
                    and abs(y - last_y) < MOVE_DISTANCE
                ):
                    return
                self._last_move = (now, x, y)
                self._append({"type": "move", "x": int(x), "y": int(y)})

            def on_click(x, y, button, pressed):
                self._append(
                    {
                        "type": "click",
                        "x": int(x),
                        "y": int(y),
                        "button": str(getattr(button, "name", button)),
                        "pressed": bool(pressed),
                    }
                )

            def on_scroll(x, y, dx, dy):
                self._append(
                    {
                        "type": "scroll",
                        "x": int(x),
                        "y": int(y),
                        "dx": int(dx),
                        "dy": int(dy),
                    }
                )

            def on_key(key, pressed):
                self._append(
                    {
                        "type": "key",
                        "key": _key_to_text(key),
                        "pressed": bool(pressed),
                    }
                )

            self._mouse_listener = mouse.Listener(
                on_move=on_move,
                on_click=on_click,
                on_scroll=on_scroll,
            )
            self._keyboard_listener = keyboard.Listener(
                on_press=lambda key: on_key(key, True),
                on_release=lambda key: on_key(key, False),
            )
            self._mouse_listener.start()
            self._keyboard_listener.start()

        threading.Thread(
            target=self._watch_limit,
            name="JARVIS-RecorderLimit",
            daemon=True,
        ).start()
        log.info("[RECORDER] Запись «%s» начата.", self._name)
        return {"name": self._name, "recording": True}

    def _append(self, event):
        with self._lock:
            if not self._recording:
                return
            event["t"] = round(time.monotonic() - self._started, 3)
            self._events.append(event)

    def _watch_limit(self):
        deadline = time.monotonic() + MAX_RECORD_SECONDS
        while not self._stop.wait(0.25):
            if time.monotonic() >= deadline:
                try:
                    self.stop()
                except Exception:
                    pass
                break

    def stop(self):
        with self._lock:
            if not self._recording:
                raise RuntimeError("Запись не идёт.")
            self._recording = False
            events = list(self._events)
            name = self._name
            mouse_listener = self._mouse_listener
            keyboard_listener = self._keyboard_listener
            self._mouse_listener = None
            self._keyboard_listener = None
        self._stop.set()
        for listener in (mouse_listener, keyboard_listener):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
        payload = {
            "name": name,
            "created_at": time.time(),
            "duration": events[-1]["t"] if events else 0.0,
            "events": events,
        }
        path = self._path(name)
        self.folder.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.info(
            "[RECORDER] Запись «%s» сохранена: %s событий.",
            name,
            len(events),
        )
        return {
            "name": name,
            "path": str(path),
            "events": len(events),
            "duration": payload["duration"],
        }

    @property
    def recording(self):
        return self._recording

    # ------------------------------------------------------------------
    # Воспроизведение
    # ------------------------------------------------------------------

    def list(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        items = []
        for path in sorted(self.folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            items.append(
                {
                    "name": data.get("name") or path.stem,
                    "events": len(data.get("events") or []),
                    "duration": data.get("duration") or 0,
                    "path": str(path),
                }
            )
        return items

    def load(self, name):
        path = self._path(name)
        if not path.exists():
            raise FileNotFoundError(f"Запись «{name}» не найдена.")
        data = json.loads(path.read_text(encoding="utf-8"))
        events = data.get("events")
        if not isinstance(events, list):
            raise ValueError("Повреждённый файл записи.")
        return data

    def replay(self, name, speed=1.0, wait=True):
        if self._replaying:
            raise RuntimeError("Воспроизведение уже идёт.")
        data = self.load(name)
        try:
            speed = max(0.2, min(10.0, float(speed or 1.0)))
        except (TypeError, ValueError):
            speed = 1.0
        self._stop.clear()
        self._replaying = True
        target = self._play
        args = (data.get("events") or [], speed)
        if wait:
            try:
                target(*args)
            finally:
                self._replaying = False
            return {"name": name, "events": len(data.get("events") or [])}
        self._replay_thread = threading.Thread(
            target=self._play_thread,
            args=args,
            name="JARVIS-Replay",
            daemon=True,
        )
        self._replay_thread.start()
        return {"name": name, "events": len(data.get("events") or [])}

    def _play_thread(self, events, speed):
        try:
            self._play(events, speed)
        finally:
            self._replaying = False

    def _play(self, events, speed):
        from pynput import keyboard, mouse

        mouse_controller = mouse.Controller()
        key_controller = keyboard.Controller()
        started = time.monotonic()
        for event in events:
            if self._stop.is_set():
                break
            try:
                delay = float(event.get("t") or 0.0) / speed
            except (TypeError, ValueError):
                continue
            remaining = started + delay - time.monotonic()
            if remaining > 0 and self._stop.wait(remaining):
                break
            kind = event.get("type")
            try:
                if kind == "move":
                    mouse_controller.position = (
                        int(event.get("x") or 0),
                        int(event.get("y") or 0),
                    )
                elif kind == "click":
                    button = getattr(
                        mouse.Button,
                        str(event.get("button") or "left"),
                        mouse.Button.left,
                    )
                    mouse_controller.position = (
                        int(event.get("x") or 0),
                        int(event.get("y") or 0),
                    )
                    if event.get("pressed"):
                        mouse_controller.press(button)
                    else:
                        mouse_controller.release(button)
                elif kind == "scroll":
                    mouse_controller.position = (
                        int(event.get("x") or 0),
                        int(event.get("y") or 0),
                    )
                    mouse_controller.scroll(
                        int(event.get("dx") or 0),
                        int(event.get("dy") or 0),
                    )
                elif kind == "key":
                    key = _text_to_key(event.get("key"))
                    if event.get("pressed"):
                        key_controller.press(key)
                    else:
                        key_controller.release(key)
            except Exception as error:
                log.info("[RECORDER] Событие пропущено: %s", error)
        log.info("[RECORDER] Воспроизведение завершено.")

    def cancel(self):
        self._stop.set()
        self._replaying = False

    @property
    def replaying(self):
        return self._replaying

    def delete(self, name):
        path = self._path(name)
        if not path.exists():
            return False
        path.unlink()
        return True

    def _path(self, name):
        return self.folder / f"{_slug(name)}.json"


_RECORDER = None
_RECORDER_LOCK = threading.Lock()


def get_recorder():
    global _RECORDER
    with _RECORDER_LOCK:
        if _RECORDER is None:
            _RECORDER = Recorder()
        return _RECORDER
