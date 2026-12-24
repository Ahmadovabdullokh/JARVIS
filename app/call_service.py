"""Звонки JARVIS (бесплатно, без телефонии): уведомления и живой разговор.

Звонок — это событие с текстом и голосовым сообщением, которое
показывается как входящий вызов:
  * в Android-приложении JARVIS (экран входящего звонка, рингтон,
    ответ/отклонение, голосовое сообщение и живой разговор);
  * в HUD на ПК / PWA (оверлей звонка, рингтон, озвучка).

События доставляются телефону через защищённый long-poll
``GET /call/events``: сервер ждёт изменение ревизии вызова и отвечает
сразу, поэтому батарея почти не расходуется. Состояние звонка:
``ringing`` → ``answered`` → ``ended`` / ``declined`` / ``missed``.
Направление ``to_phone`` — звонок с ПК на телефон, ``to_pc`` — с телефона
на JARVIS. После ответа звонок остаётся ``answered``: телефон шлёт реплики
на ``POST /call/turn``, получает ответ и озвучку голосом персонажа.

Публичные функции модуля работают с singleton-сервисом; конфиг —
секция ``calls`` в ``config.json`` (см. ``DEFAULT_CALLS_CONFIG``).
"""

import asyncio
import re
import threading
import time
import uuid
from pathlib import Path

from app import characters, persona
from app import config as config_module
from app.logging import get_logger
from app.paths import DATA_DIR

log = get_logger(__name__)

CALLS_DIR = DATA_DIR / "calls"
ACTIVE_STATES = {"ringing", "answered"}
TERMINAL_STATES = {"ended", "declined", "missed"}
MAX_HISTORY = 50
# Edge TTS иногда отвечает NoAudioReceived на основной голос; несколько
# повторов тем же голосом сохраняют голос персонажа одинаковым во всех
# репликах звонка, и только потом используется запасной голос.
TTS_VOICE_ATTEMPTS = 3
TTS_RETRY_DELAY = 0.35
# Сколько ждём ответ обычного агента ПК на реплику в звонке. Меньше
# read-timeout Android-клиента (120 c), чтобы телефон успел получить
# осмысленный ответ, а не сетевую ошибку.
VOICE_AGENT_TIMEOUT = 100.0

DEFAULT_CALLS_CONFIG = {
    "enabled": True,
    "on_task_done": True,
    "on_task_failed": True,
    "on_schedule_done": True,
    "include_result": True,
    "result_chars": 220,
    "ring_timeout_seconds": 45,
    "call_ttl_seconds": 120,
    "desktop_ring": True,
    "android_ring": True,
    "ringtone": "system",
    "vibrate": True,
    "audio": True,
}

_BOOL_KEYS = {
    "enabled",
    "on_task_done",
    "on_task_failed",
    "on_schedule_done",
    "include_result",
    "desktop_ring",
    "android_ring",
    "vibrate",
    "audio",
}
_INT_KEYS = {
    "result_chars": (20, 2000),
    "ring_timeout_seconds": (5, 300),
    "call_ttl_seconds": (10, 3600),
}

_CALL_VERB = (
    r"(?:позвон\w*|перезвон\w*|звони\b|набер\w*|сдела\w*\s+звонок|"
    r"организу\w*\s+звонок)"
)
_CALL_WHEN = (
    r"(?:когда|как\s+только|после\s+того\s+как|"
    r"по\s+завершени\w*|по\s+окончани\w*)"
)
_CALL_DONE = (
    r"(?:законч\w*|заверш\w*|выполн\w*|готов\w*|сдела\w*|"
    r"разбер\w*|освобод\w*|справ\w*)"
)
_CALL_WHEN_DONE_RE = re.compile(
    rf"{_CALL_VERB}.*{_CALL_WHEN}.*{_CALL_DONE}",
    re.IGNORECASE | re.DOTALL,
)
_CALL_WHEN_DONE_REVERSED_RE = re.compile(
    rf"{_CALL_WHEN}.*{_CALL_DONE}.*{_CALL_VERB}",
    re.IGNORECASE | re.DOTALL,
)
_CALL_AFTER_DONE_RE = re.compile(
    rf"{_CALL_DONE}.*{_CALL_VERB}",
    re.IGNORECASE | re.DOTALL,
)


class CallInactiveError(Exception):
    """Попытка реплики в звонке, который ещё не отвечен или уже завершён."""


_EVENT_LISTENERS = []
_EVENT_LISTENERS_LOCK = threading.Lock()


def subscribe_events(callback):
    """Регистрирует обработчик событий звонка: callback(type, call, active).

    ``active`` — есть ли после события активный звонок (ringing/answered).
    Нужен, чтобы ПК выключал микрофон на время звонка.
    """

    if not callable(callback):
        return
    with _EVENT_LISTENERS_LOCK:
        if callback not in _EVENT_LISTENERS:
            _EVENT_LISTENERS.append(callback)


def unsubscribe_events(callback):
    with _EVENT_LISTENERS_LOCK:
        try:
            _EVENT_LISTENERS.remove(callback)
        except ValueError:
            pass


def _notify_event_listeners(event_type, payload, active):
    with _EVENT_LISTENERS_LOCK:
        listeners = list(_EVENT_LISTENERS)
    for callback in listeners:
        try:
            callback(event_type, payload, bool(active))
        except Exception as error:
            log.info(
                "[CALL] Обработчик события %s не сработал: %s: %s",
                event_type,
                type(error).__name__,
                error,
            )


class VoiceCallSession:
    """История и системный промпт одного живого телефонного разговора."""

    def __init__(self, call_id, system_prompt, initial_text=""):
        self.call_id = str(call_id or "")
        self.system_prompt = str(system_prompt or "")
        initial = _clean_speech(initial_text, limit=1200)
        self.history = []
        if initial:
            # Первая фраза звонка уже прозвучала на телефоне — это реплика
            # ассистента, чтобы следующий ответ продолжал разговор.
            self.history.append({"role": "assistant", "content": initial})
        self.lock = threading.Lock()


def _persona_config(raw=None):
    raw = raw if raw is not None else _raw_config()
    try:
        return persona.normalize_config(raw)
    except Exception:
        return persona.normalize_config({"persona": {}})


def _character_call_line(raw, key):
    try:
        return persona.character_line(persona.normalize_config(raw), key)
    except Exception:
        return persona.character_line({"persona": {}}, key)


def _default_character_name(raw=None):
    try:
        return _persona_config(raw)["name"]
    except Exception:
        return "JARVIS"


def _normalized_text(text):
    return str(text or "").replace("ё", "е").replace("Ё", "Е").strip()


_IMMEDIATE_RE = re.compile(
    r"^(?:джарвис[,\s]+)?(?:ну[,\s]+)?(?:пожалуйста[,\s]+)?"
    r"(?P<verb>позвони|перезвони|звони|набери|сделай\s+звонок|"
    r"организуй\s+звонок)"
    r"[\s,]*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_IMMEDIATE_FILLERS = (
    r"(?:мне|меня|сейчас|срочно|пожалуйста|на\s+телефон|"
    r"прямо\s+сейчас|давай|же)"
)
_IMMEDIATE_ONLY_RE = re.compile(
    rf"^(?:{_IMMEDIATE_FILLERS}[\s,]*)*$",
    re.IGNORECASE,
)
_DEFER_RE = re.compile(
    r"(?:когда|как\s+только|после\s+того|через|законч\w*|заверш\w*|"
    r"выполн\w*|сделаешь|освобод\w*|разбер\w*|напомни\w*|"
    r"\bчас(?:а|ов)?\b|\bминут\w*|\bсекунд\w*)",
    re.IGNORECASE,
)
_DELAY_RE = re.compile(
    r"через\s+(\d+(?:[.,]\d+)?)\s*"
    r"(секунд\w*|сек\w*|минут\w*|мин\w*|час\w*)",
    re.IGNORECASE,
)
_DELAYED_VERB_RE = re.compile(
    r"(?:позвони\w*|перезвони\w*|звони\b|набери\w*|"
    r"сделай\s+звонок|организуй\s+звонок|напомни\w*)",
    re.IGNORECASE,
)


def parse_immediate_call(text):
    """«Позвони мне» → {'message': '...'} (или None)."""

    value = _normalized_text(text)
    if not value:
        return None
    lower = value.lower().strip(" .!?…")
    if _DEFER_RE.search(lower):
        return None
    if re.search(r"\bне\s+(?:позвон\w*|перезвон\w*|набер\w*|звони\b)", lower):
        return None
    match = _IMMEDIATE_RE.match(lower)
    if not match:
        return None
    rest = match.group("rest").strip(" ,.!?…-—")
    if not rest or _IMMEDIATE_ONLY_RE.match(rest):
        return {"message": ""}
    # «позвони (мне) и скажи ...»
    say = re.search(
        r"(?:^|[\s,])(?:и\s+)?(?:скажи|сообщи|передай)\s+"
        r"(?:что\s+)?(.+)$",
        rest,
        re.IGNORECASE,
    )
    if say:
        message = say.group(1).strip(" ,.!?…-—")
        return {"message": message}
    if re.search(r"\b(?:мне|меня)\b", rest, re.IGNORECASE) or rest.startswith("и "):
        # «позвони мне, хочу проверить связь» / «звони и расскажи шутку» —
        # звоним сейчас, текст звонка стандартный.
        return {"message": ""}
    return None


def parse_delayed_call(text):
    """«Позвони мне через 10 минут» → {'delay_seconds', 'message'}."""

    value = _normalized_text(text)
    lower = value.lower()
    if not value or wants_call_on_finish(value):
        return None
    if not _DELAYED_VERB_RE.search(lower):
        return None
    match = _DELAY_RE.search(lower)
    if not match:
        return None
    try:
        amount = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    unit = match.group(2).lower()
    if unit.startswith("сек"):
        multiplier = 1.0
    elif unit.startswith("мин"):
        multiplier = 60.0
    else:
        multiplier = 3600.0
    delay = max(1.0, min(86400.0, amount * multiplier))
    message = ""
    say = re.search(
        r"(?:и\s+)?(?:скажи|сообщи|передай)\s+(?:что\s+)?(.+?)[.!?…]*$",
        value,
        re.IGNORECASE,
    )
    if not say:
        say = re.search(r"\bчто\s+(.+?)[.!?…]*$", value, re.IGNORECASE)
    if say:
        candidate = say.group(1).strip(" ,.!?…-—")
        # Отбрасываем хвост самого указания времени, если он попал в текст.
        if candidate and not _DELAY_RE.search(candidate.lower()):
            message = candidate
    return {"delay_seconds": delay, "message": message}


def _plural_ru(number, one, few, many):
    value = int(round(number))
    if value % 10 == 1 and value % 100 != 11:
        return one
    if 2 <= value % 10 <= 4 and not 12 <= value % 100 <= 14:
        return few
    return many


def _human_delay(seconds):
    seconds = float(seconds or 0)
    if seconds < 60:
        value = max(1, int(round(seconds)))
        return f"{value} {_plural_ru(value, 'секунду', 'секунды', 'секунд')}"
    if seconds < 3600:
        value = max(1, int(round(seconds / 60.0)))
        return f"{value} {_plural_ru(value, 'минуту', 'минуты', 'минут')}"
    value = max(1, int(round(seconds / 3600.0)))
    return f"{value} {_plural_ru(value, 'час', 'часа', 'часов')}"


def wants_call_on_finish(text):
    """Определяет просьбу «позвони мне, когда закончишь»."""

    value = _normalized_text(text).lower()
    if not value:
        return False
    if re.search(
        r"\bне\s+(?:позвон\w*|перезвон\w*|набер\w*|звони\b)",
        value,
    ):
        # «Не звони мне…» — не считаем просьбой.
        return False
    if _CALL_WHEN_DONE_RE.search(value):
        return True
    if _CALL_WHEN_DONE_REVERSED_RE.search(value):
        return True
    return bool(_CALL_AFTER_DONE_RE.search(value))


def _raw_config():
    try:
        data = config_module.read_config_file()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def calls_config(raw=None):
    """Секция calls с дефолтами (читается из config.json)."""

    if raw is None:
        raw = _raw_config()
    section = raw.get("calls") if isinstance(raw, dict) else {}
    if not isinstance(section, dict):
        section = {}
    result = dict(DEFAULT_CALLS_CONFIG)
    for key, default in DEFAULT_CALLS_CONFIG.items():
        if key not in section:
            continue
        value = section[key]
        if isinstance(default, bool):
            result[key] = bool(value)
        elif isinstance(default, int):
            try:
                number = int(value)
            except (TypeError, ValueError):
                number = default
            if key in _INT_KEYS:
                low, high = _INT_KEYS[key]
                number = max(low, min(high, number))
            result[key] = number
        else:
            result[key] = str(value or default)
    if result.get("ringtone") not in {"system", "custom"}:
        result["ringtone"] = "system"
    return result


def public_settings():
    return calls_config()


def update_settings(updates):
    """Сохраняет настройки звонков в config.json (только известные поля)."""

    if not isinstance(updates, dict):
        raise ValueError("Некорректные настройки звонков.")
    raw = _raw_config()
    if not raw:
        raw = {}
    section = raw.get("calls")
    if not isinstance(section, dict):
        section = {}
    merged = dict(section)
    current = calls_config({"calls": section})
    for key in _BOOL_KEYS:
        if key in updates:
            merged[key] = bool(updates[key])
    for key in _INT_KEYS:
        if key in updates:
            try:
                number = int(updates[key])
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"calls.{key}: ожидалось целое число."
                ) from error
            low, high = _INT_KEYS[key]
            merged[key] = max(low, min(high, number))
    if "ringtone" in updates:
        value = str(updates["ringtone"] or "system")
        if value not in {"system", "custom"}:
            raise ValueError("calls.ringtone: system или custom.")
        merged["ringtone"] = value
    # Неизвестные ключи из старого конфига не теряем.
    for key, value in current.items():
        merged.setdefault(key, value)
    raw["calls"] = merged
    config_module.save_config(raw)
    return calls_config(raw)


def _rate_string(rate):
    try:
        value = int(rate)
    except (TypeError, ValueError):
        value = 175
    percent = int((value - 175) / 175 * 100)
    percent = max(-50, min(50, percent))
    return f"{percent:+d}%"


def _clean_speech(text, limit=None):
    value = str(text or "").strip()
    if not value:
        return ""
    try:
        value = persona.clean_for_speech(value)
    except Exception:
        value = re.sub(r"\s+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    if limit:
        limit = int(limit)
        if len(value) > limit:
            value = value[:limit].rstrip() + "…"
    return value


def _short_title(title, limit=80):
    value = str(title or "Задача").strip()
    if value.lower().startswith("запрос:"):
        value = value.split(":", 1)[1].strip() or "Задача"
    value = _clean_speech(value, limit=limit)
    return value or "Задача"


def build_call_text(task, status, detail="", cfg=None):
    """Текст голосового сообщения для завершившейся задачи."""

    cfg = cfg or calls_config()
    meta = task.get("meta") if isinstance(task, dict) else {}
    if not isinstance(meta, dict):
        meta = {}
    custom = _clean_speech(meta.get("call_message") or "")
    if custom:
        return custom

    title = _short_title(task.get("title") if isinstance(task, dict) else "")
    if status == "failed":
        text = f"Задача «{title}» завершилась с ошибкой."
    else:
        text = f"Задача «{title}» завершена."

    if cfg.get("include_result"):
        snippet = _clean_speech(detail, limit=cfg.get("result_chars", 220))
        if snippet:
            if status == "failed":
                text += f" {snippet}"
            else:
                text += f" Результат: {snippet}"
    return text.strip()


def handle_direct_call(text, address="сэр"):
    """Обрабатывает явные команды звонка без участия LLM.

    Возвращает ``(handled, reply_text)``. Нужен, чтобы «позвони мне»
    работало в любом режиме чата (включая code, где инструменты звонка
    не входят в набор кодового агента).
    """

    immediate = parse_immediate_call(text)
    delayed = None if immediate is not None else parse_delayed_call(text)
    if immediate is None and delayed is None:
        return False, ""
    cfg = calls_config()
    if not cfg.get("enabled"):
        return True, (
            "Звонки отключены в настройках (calls.enabled). "
            "Включите их в разделе «Звонки»."
        )
    if immediate is not None:
        call = get_call_service().call_me(immediate.get("message", ""))
        if not call:
            return True, "Не удалось создать звонок."
        log.info("[CALL] Прямой вызов по команде пользователя.")
        return True, f"Звоню, {address}."
    result = schedule_call(
        delayed["delay_seconds"],
        delayed.get("message", ""),
    )
    human = _human_delay(result.get("delay_seconds", 0))
    log.info(
        f"[CALL] Отложенный звонок через "
        f"{int(round(result.get('delay_seconds', 0)))} с."
    )
    return True, f"Хорошо, позвоню через {human}."


def schedule_call(delay_seconds, message="", title="Звонок-напоминание"):
    """Запланировать звонок через delay_seconds (для «позвони через N минут»)."""

    try:
        delay = float(delay_seconds)
    except (TypeError, ValueError):
        delay = 0.0
    delay = max(1.0, min(86400.0, delay))
    raw = _raw_config()
    text = _clean_speech(message) or (
        f"Напоминание от {_default_character_name(raw)}."
    )
    service = get_call_service()
    timer = threading.Timer(
        delay,
        service.create_call_safe,
        kwargs={
            "title": str(title or "Звонок-напоминание"),
            "text": text,
            "reason": "reminder",
            "force": False,
        },
    )
    timer.daemon = True
    timer.name = "JARVIS-CallSchedule"
    timer.start()
    return {"scheduled": True, "delay_seconds": delay, "text": text}


class CallService:
    def __init__(self, calls_dir=None):
        self.calls_dir = Path(calls_dir) if calls_dir else CALLS_DIR
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._current = None
        self._history = {}
        self._order = []
        self._revision = 0
        self._timers = {}
        self._timer_gen = {}
        self._pending_ui_events = []
        self._pending_replies = {}
        self._voice_sessions = {}
        self._tts_entries = {}

    # ------------------------------------------------------------------
    # Состояние и события
    # ------------------------------------------------------------------

    def _revision_bump_locked(self):
        self._revision += 1
        self._condition.notify_all()

    @staticmethod
    def public_call(call):
        if not isinstance(call, dict):
            return None
        data = dict(call)
        data.pop("ring_timer", None)
        data.pop("task_id", None)
        return data

    def _publish(self, event_type, payload, active=None):
        try:
            from app.main import publish_ui_event

            publish_ui_event(event_type, payload)
        except Exception as error:
            log.info(
                f"[CALL] Не удалось опубликовать {event_type}: "
                f"{type(error).__name__}: {error}"
            )
        if active is None:
            try:
                active = self.current_call() is not None
            except Exception:
                active = event_type in {"call_incoming", "call_answered"}
        _notify_event_listeners(event_type, payload, bool(active))

    def _publish_locked(self, event_type, call):
        payload = self.public_call(call)
        # active фиксируем в момент события: при замене одного звонка
        # другим call_ended уже не должен выглядеть активным.
        active = (
            isinstance(call, dict)
            and call.get("state") in ACTIVE_STATES
        )
        # Публикуем после отпускания lock, чтобы UI-обработчик не ждал.
        self._pending_ui_events.append((event_type, payload, active))

    def _take_pending_events_locked(self):
        pending = list(self._pending_ui_events)
        self._pending_ui_events = []
        return pending

    def _flush_pending(self, pending):
        for event_type, payload, active in pending or []:
            self._publish(event_type, payload, active)

    def _flush_ui_events(self):
        with self._lock:
            pending = self._take_pending_events_locked()
        self._flush_pending(pending)

    def state_payload(self):
        with self._lock:
            current = self.public_call(self._current)
            return {
                "revision": self._revision,
                "call": current,
            }

    def wait_for_change(self, after_revision=None, timeout=25.0, stop_event=None):
        """Long-poll: ждёт ревизию больше after_revision или таймаут."""

        try:
            timeout = max(0.0, min(30.0, float(timeout)))
        except (TypeError, ValueError):
            timeout = 25.0
        after = None
        if after_revision is not None:
            try:
                after = int(after_revision)
            except (TypeError, ValueError):
                after = None
        with self._condition:
            if after is not None:
                deadline = time.monotonic() + timeout
                while self._revision <= after:
                    # Рестарт сервера или reset() сбросил ревизию: клиент
                    # со старым after не должен ждать до таймаута.
                    if after > self._revision:
                        break
                    if stop_event is not None and stop_event.is_set():
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(min(remaining, 1.0))
            return {
                "revision": self._revision,
                "call": self.public_call(self._current),
            }

    def current_call(self, include_terminal=False):
        with self._lock:
            if self._current is None:
                return None
            if not include_terminal and self._current.get("state") not in ACTIVE_STATES:
                return None
            return self.public_call(self._current)

    def snapshot(self):
        """Активный звонок для bootstrap/снимка HUD."""

        with self._lock:
            if self._current is None:
                return None
            if self._current.get("state") not in ACTIVE_STATES:
                return None
            return self.public_call(self._current)

    def history(self, limit=20):
        with self._lock:
            return [
                self.public_call(self._history[item])
                for item in self._order[-max(1, int(limit or 20)):]
                if item in self._history
            ]

    # ------------------------------------------------------------------
    # Создание звонка
    # ------------------------------------------------------------------

    def _cleanup_audio(self):
        try:
            if not self.calls_dir.exists():
                return
            now = time.time()
            for path in self.calls_dir.glob("*.mp3"):
                try:
                    if now - path.stat().st_mtime > 86400:
                        path.unlink()
                except OSError:
                    pass
        except Exception:
            pass

    def _current_character(self, raw=None):
        raw = raw if raw is not None else _raw_config()
        try:
            item = characters.public_item(
                persona.normalize_config(raw)["character"]
            )
        except Exception:
            item = characters.public_item("jarvis")
        return item

    def create_call(
        self,
        title="",
        text="",
        reason="manual",
        force=False,
        task_id="",
        direction="to_phone",
    ):
        raw = _raw_config()
        cfg = calls_config(raw)
        if not cfg.get("enabled") and not force:
            log.info("[CALL] Звонок пропущен: calls.enabled = false.")
            return None

        direction = str(direction or "to_phone").strip().lower()
        if direction not in {"to_phone", "to_pc"}:
            direction = "to_phone"
        phone_outgoing = direction == "to_pc"
        character = self._current_character(raw)
        clean = _clean_speech(text) or f"Звонок от {character['name']}."
        clean = clean[:2000]
        if not str(title or "").strip():
            title = (
                f"Звонок {character['name']}"
                if phone_outgoing
                else f"Звонок от {character['name']}"
            )
        now = time.time()
        call_id = uuid.uuid4().hex[:12]
        call = {
            "id": call_id,
            "title": _short_title(title),
            "text": clean,
            "reason": str(reason or "manual"),
            "state": "answered" if phone_outgoing else "ringing",
            "created": now,
            "answered_by": "android" if phone_outgoing else "",
            "direction": direction,
            "live": True,
            "audio_ready": False,
            "audio_url": "",
            "character": character,
            "desktop": False if phone_outgoing else bool(cfg.get("desktop_ring", True)),
            "android": True if phone_outgoing else bool(cfg.get("android_ring", True)),
            "ringtone": cfg.get("ringtone", "system"),
            "vibrate": bool(cfg.get("vibrate", True)) and not phone_outgoing,
            "task_id": str(task_id or ""),
        }

        with self._lock:
            previous = self._current
            if previous is not None and previous.get("state") in ACTIVE_STATES:
                self._finish_locked(previous, "ended", publish=True)
            self._current = call
            self._history[call_id] = call
            self._order.append(call_id)
            while len(self._order) > MAX_HISTORY:
                old = self._order.pop(0)
                self._history.pop(old, None)
            self._revision_bump_locked()
            if phone_outgoing:
                self._publish_locked("call_answered", call)
                self._schedule_ttl_locked(call, cfg)
            else:
                self._publish_locked("call_incoming", call)
                ring_timeout = max(
                    5, int(cfg.get("ring_timeout_seconds", 45))
                )
                self._schedule_timer_locked(
                    call_id,
                    ring_timeout,
                    f"JARVIS-CallRing-{call_id}",
                    self._ring_timeout,
                )
            pending_events = self._take_pending_events_locked()

        self._flush_pending(pending_events)
        self._cleanup_audio()
        if cfg.get("audio", True):
            thread = threading.Thread(
                target=self._generate_audio_thread,
                args=(call_id, clean, raw),
                name=f"JARVIS-CallAudio-{call_id}",
                daemon=True,
            )
            thread.start()
        log.info(
            f"[CALL] Создан звонок {call_id} "
            f"(направление: {direction}, причина: {call['reason']}, "
            f"текст: {len(clean)} симв.)."
        )
        return self.public_call(call)

    def start_outgoing_call(self, by="android", text=""):
        """Инициирует звонок с телефона на JARVIS (уже отвеченный)."""

        raw = _raw_config()
        cfg = calls_config(raw)
        if not cfg.get("enabled"):
            log.info("[CALL] Исходящий звонок пропущен: calls.enabled = false.")
            return None
        pconf = _persona_config(raw)
        greeting = _clean_speech(text) or persona.call_greeting(pconf)
        call = self.create_call(
            title=f"Звонок {pconf['name']}",
            text=greeting,
            reason="outgoing",
            force=False,
            direction="to_pc",
        )
        if call is not None:
            log.info(
                f"[CALL] Исходящий звонок с телефона {call['id']} "
                f"(by: {by})."
            )
        return call

    def create_call_safe(self, **kwargs):
        try:
            return self.create_call(**kwargs)
        except Exception as error:
            log.info(
                f"[CALL] Ошибка отложенного звонка: "
                f"{type(error).__name__}: {error}"
            )
            return None

    # ------------------------------------------------------------------
    # Аудио
    # ------------------------------------------------------------------

    def audio_path(self, call_id):
        value = str(call_id or "").strip()
        if not re.fullmatch(r"[0-9a-f]{6,32}", value):
            return None
        path = self.calls_dir / f"{value}.mp3"
        return path if path.is_file() else None

    def _generate_audio_thread(self, call_id, text, raw):
        try:
            path = self.calls_dir / f"{call_id}.mp3"
            self.calls_dir.mkdir(parents=True, exist_ok=True)
            if self._synthesize_audio(text, path, raw):
                with self._lock:
                    call = self._history.get(call_id)
                    if call is not None and path.is_file() and path.stat().st_size > 0:
                        call["audio_ready"] = True
                        call["audio_url"] = f"/call/audio/{call_id}.mp3"
                        self._revision_bump_locked()
        except Exception as error:
            log.info(
                f"[CALL] Аудио не создано: "
                f"{type(error).__name__}: {error}"
            )

    def _tts_options(self, raw):
        try:
            from app.tts import BLOCKED_VOICES
        except Exception:
            BLOCKED_VOICES = set()
        tts_config = config_module.get_tts_config(raw)
        pitch = str(tts_config.get("pitch") or "-12Hz")
        rate = _rate_string(tts_config.get("rate", 175))
        candidates = []
        for item in [
            tts_config.get("voice"),
            *(tts_config.get("voices") or []),
            *(tts_config.get("fallback_voices") or []),
        ]:
            value = str(item or "").strip()
            if value and value not in candidates and value not in BLOCKED_VOICES:
                candidates.append(value)
        if not candidates:
            candidates = ["en-US-BrianMultilingualNeural"]
        return candidates, pitch, rate

    def _synthesize_audio(self, text, path, raw):
        """Edge TTS → mp3 голосом активного персонажа (бесплатно).

        Пробует голоса из цепочки персонажа по очереди: часть голосов
        Edge может временно отвечать NoAudioReceived.
        """

        import edge_tts

        candidates, pitch, rate = self._tts_options(raw)

        async def _save():
            last_error = None
            for voice in candidates:
                for attempt in range(1, TTS_VOICE_ATTEMPTS + 1):
                    try:
                        try:
                            if path.exists():
                                path.unlink()
                        except OSError:
                            pass
                        communicate = edge_tts.Communicate(
                            text=text,
                            voice=voice,
                            rate=rate,
                            volume="+0%",
                            pitch=pitch,
                            connect_timeout=6,
                            receive_timeout=20,
                        )
                        await communicate.save(str(path))
                        if path.is_file() and path.stat().st_size > 0:
                            log.info(f"[CALL] Аудио звонка: голос {voice}.")
                            return True
                    except Exception as error:
                        last_error = error
                        if attempt < TTS_VOICE_ATTEMPTS:
                            await asyncio.sleep(
                                TTS_RETRY_DELAY * attempt
                            )
            raise last_error or RuntimeError("пустой аудиофайл")

        return bool(asyncio.run(_save()))

    def _cleanup_tts_entries_locked(self):
        now = time.time()
        expired = [
            turn_id
            for turn_id, entry in self._tts_entries.items()
            if now > entry[2]
        ]
        for turn_id in expired:
            self._tts_entries.pop(turn_id, None)

    def _register_tts(self, text, raw, ttl=180.0):
        turn_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._cleanup_tts_entries_locked()
            self._tts_entries[turn_id] = (
                str(text),
                raw if isinstance(raw, dict) else {},
                time.time() + float(ttl),
            )
        return turn_id

    def get_tts_entry(self, turn_id):
        value = str(turn_id or "").strip()
        if not re.fullmatch(r"[0-9a-f]{6,32}", value):
            return None
        with self._lock:
            self._cleanup_tts_entries_locked()
            entry = self._tts_entries.get(value)
            if entry is None:
                return None
            return entry[0], entry[1]

    def iter_tts_chunks(self, text, raw):
        """Поток mp3-чанков Edge TTS для живого звонка.

        Позволяет телефону начать воспроизведение ответа через ~2 секунды,
        не дожидаясь полной синхронизации файла (Edge отдаёт длинный текст
        медленнее реального времени).
        """

        import edge_tts

        value = _clean_speech(text)
        if not value:
            return
        candidates, pitch, rate = self._tts_options(raw)

        async def generate():
            last_error = None
            for voice in candidates:
                for attempt in range(1, TTS_VOICE_ATTEMPTS + 1):
                    yielded = False
                    try:
                        communicate = edge_tts.Communicate(
                            text=value,
                            voice=voice,
                            rate=rate,
                            volume="+0%",
                            pitch=pitch,
                            connect_timeout=6,
                            receive_timeout=20,
                        )
                        async for chunk in communicate.stream():
                            if chunk.get("type") != "audio":
                                continue
                            data = chunk.get("data") or b""
                            if data:
                                yielded = True
                                yield data
                        if yielded:
                            log.info(
                                f"[CALL] Поток озвучки: голос {voice}."
                            )
                            return
                    except Exception as error:
                        last_error = error
                        if yielded:
                            raise
                    if attempt < TTS_VOICE_ATTEMPTS:
                        await asyncio.sleep(TTS_RETRY_DELAY * attempt)
            raise last_error or RuntimeError("пустой аудиопоток")

        loop = asyncio.new_event_loop()
        agen = generate()
        try:
            while True:
                try:
                    chunk = loop.run_until_complete(agen.__anext__())
                except StopAsyncIteration:
                    break
                yield chunk
        finally:
            # Закрываем async-генератор и оставшиеся задачи (aiohttp-сессия
            # edge_tts), иначе при обрыве соединения остаются
            # "Unclosed client session" и "Task was destroyed".
            try:
                loop.run_until_complete(agen.aclose())
            except Exception:
                pass
            try:
                pending = [
                    task
                    for task in asyncio.all_tasks(loop)
                    if not task.done()
                ]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Живой разговор (телефон ↔ JARVIS)
    # ------------------------------------------------------------------

    def _voice_session_for(self, call_id=None):
        """Возвращает (public_call, VoiceCallSession) для отвеченного звонка."""

        with self._lock:
            call = self._match_call_locked(call_id)
            if call is None or call.get("state") != "answered":
                return None, None
            session = self._voice_sessions.get(call["id"])
            if session is None:
                raw = _raw_config()
                pconf = _persona_config(raw)
                try:
                    system_prompt = persona.build_call_system_prompt(pconf)
                except Exception:
                    system_prompt = persona.build_system_prompt(pconf)
                session = VoiceCallSession(
                    call["id"],
                    system_prompt,
                    call.get("text") or "",
                )
                self._voice_sessions[call["id"]] = session
            return self.public_call(call), session

    def _ask_pc_agent(self, text, timeout=None, call_id=""):
        """Передаёт реплику в обычный чат ПК и ждёт ответ агента.

        Возвращает:
          * текст ответа — агент ответил;
          * ``""`` — реплика принята, но агент не успел за таймаут
            (задача продолжается в чате на компьютере);
          * ``None`` — главный цикл JARVIS не запущен, нужен фолбэк.
        """

        try:
            from app.main import assistant_running, submit_chat_message
        except Exception:
            return None
        try:
            if not assistant_running():
                return None
        except Exception:
            return None

        done = threading.Event()
        answer = {}
        call_key = str(call_id or "").strip()

        def abort():
            if not done.is_set():
                answer["aborted"] = True
                done.set()

        def on_reply(message):
            answer["text"] = str(message or "")
            done.set()

        # main.py берёт call_id из on_reply (без изменения сигнатуры
        # submit_chat_message, которую используют тесты) и отбрасывает
        # устаревшую реплику, если звонок уже завершён.
        on_reply.call_id = call_key
        on_reply.abort = abort
        if call_key:
            with self._lock:
                self._pending_replies.setdefault(call_key, []).append(abort)
        try:
            try:
                accepted = submit_chat_message(
                    text,
                    mode=None,
                    on_reply=on_reply,
                    source="call",
                )
            except Exception as error:
                log.info(
                    "[CALL] Реплика не передана агенту: %s: %s",
                    type(error).__name__,
                    error,
                )
                return None
            if not accepted:
                return None

            wait = (
                VOICE_AGENT_TIMEOUT if timeout is None else float(timeout)
            )
            if not done.wait(max(0.05, wait)):
                log.info(
                    "[CALL] Агент не ответил за %.0f c: задача продолжается "
                    "в чате на компьютере.",
                    wait,
                )
                return ""
            return str(answer.get("text") or "").strip()
        finally:
            if call_key:
                with self._lock:
                    callbacks = self._pending_replies.get(call_key)
                    if callbacks and abort in callbacks:
                        callbacks.remove(abort)
                        if not callbacks:
                            self._pending_replies.pop(call_key, None)

    @staticmethod
    def _llm_call_reply(session, user_text):
        """Голосовой фолбэк без инструментов (JARVIS ещё не запущен)."""

        try:
            from app.main import get_llm

            llm = get_llm()
        except Exception:
            llm = None
        if llm is None or not getattr(llm, "use_llm", True):
            return ""
        messages = list(session.history) + [
            {"role": "user", "content": user_text}
        ]
        try:
            if hasattr(llm, "ask_messages"):
                return llm.ask_messages(
                    messages,
                    system=session.system_prompt,
                    max_tokens=300,
                    temperature=0.55,
                )
            return llm.ask(
                user_text,
                system=session.system_prompt,
                remember=False,
            )
        except Exception as error:
            log.info(
                "[CALL] Ошибка LLM в звонке: %s: %s",
                type(error).__name__,
                error,
            )
            return ""

    @staticmethod
    def _remember_turn(session, user_text, reply_text):
        session.history.append({"role": "user", "content": user_text})
        session.history.append({"role": "assistant", "content": reply_text})
        if len(session.history) > 24:
            session.history = session.history[-24:]

    def process_voice_turn(self, call_id, text):
        """Одна реплика пользователя в живом звонке → ответ и озвучка.

        Реплика идёт через обычный агент ПК (инструменты, контекст,
        память, чат в HUD) — телефон получает тот же ответ в озвучке
        голосом персонажа. Если главный цикл JARVIS ещё не запущен,
        используется голосовой фолбэк без инструментов.

        Возвращает словарь для ``POST /call/turn``. Если звонок уже завершён
        или ещё не отвечен, выбрасывает ``CallInactiveError``.
        """

        call, session = self._voice_session_for(call_id)
        if call is None or session is None:
            raise CallInactiveError("Звонок завершён или не активен.")
        user_text = _clean_speech(text, limit=2000)
        if not user_text:
            return {
                "ok": True,
                "call_id": call["id"],
                "transcript": "",
                "reply": "",
                "empty": True,
                "audio_ready": False,
                "audio_url": "",
                "stream_url": "",
                "character": call.get("character"),
            }

        with session.lock:
            with self._lock:
                current = self._match_call_locked(session.call_id)
                if current is None or current.get("state") != "answered":
                    raise CallInactiveError("Звонок завершён или не активен.")
                # На время реплики TTL-таймер приостанавливаем, чтобы
                # долгий ответ агента не завершил звонок.
                self._cancel_timer_locked(session.call_id)

        try:
            # session.lock не держим во время ожидания агента (до 100 с):
            # звонок может завершиться или прийти новая реплика.
            reply_text = self._ask_pc_agent(
                user_text,
                call_id=session.call_id,
            )
            with self._lock:
                current = self._match_call_locked(session.call_id)
                if current is None or current.get("state") != "answered":
                    raise CallInactiveError("Звонок завершён или не активен.")

            if reply_text is None:
                # JARVIS ещё не запущен — прежний голосовой путь.
                reply_text = _clean_speech(
                    self._llm_call_reply(session, user_text),
                    limit=1200,
                )
                if not reply_text:
                    reply_text = (
                        "Прости, сейчас не получилось ответить. "
                        "Попробуй сказать ещё раз."
                    )
                with session.lock:
                    self._remember_turn(session, user_text, reply_text)
            elif not reply_text:
                # Агент принял реплику, но длинная цепочка инструментов
                # не успела за таймаут: результат появится в чате ПК.
                reply_text = (
                    "Задача выполняется, результат появится в чате "
                    "на компьютере."
                )
            else:
                reply_text = _clean_speech(reply_text, limit=1200)
                if not reply_text:
                    reply_text = (
                        "Прости, сейчас не получилось ответить. "
                        "Попробуй сказать ещё раз."
                    )
                with session.lock:
                    self._remember_turn(session, user_text, reply_text)

            audio_ready = False
            audio_url = ""
            stream_url = ""
            raw = _raw_config()
            if calls_config(raw).get("audio", True):
                turn_id = self._register_tts(reply_text, raw)
                stream_url = f"/call/tts/{turn_id}.mp3"
        finally:
            cfg = calls_config()
            with self._lock:
                current = self._match_call_locked(session.call_id)
                if (
                    current is not None
                    and current.get("state") == "answered"
                ):
                    self._schedule_ttl_locked(current, cfg)

        log.info(
            "[CALL] Реплика в звонке %s: распознано %d симв., "
            "ответ %d симв.",
            session.call_id,
            len(user_text),
            len(reply_text),
        )
        return {
            "ok": True,
            "call_id": session.call_id,
            "transcript": user_text,
            "reply": reply_text,
            "empty": False,
            "audio_ready": audio_ready,
            "audio_url": audio_url,
            "stream_url": stream_url,
            "character": call.get("character"),
        }

    # ------------------------------------------------------------------
    # Переходы состояний
    # ------------------------------------------------------------------

    def _cancel_timer_locked(self, call_id):
        timer = self._timers.pop(call_id, None)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _abort_pending_replies_locked(self, call_id):
        # Незавершённый запрос реплики к агенту ПК больше не нужен:
        # будим ожидающий поток, чтобы он не висел до таймаута.
        callbacks = self._pending_replies.pop(call_id, [])
        for abort in callbacks:
            try:
                abort()
            except Exception:
                pass

    def _schedule_timer_locked(self, call_id, delay, name, callback):
        self._cancel_timer_locked(call_id)
        token = int(self._timer_gen.get(call_id, 0)) + 1
        self._timer_gen[call_id] = token
        timer = threading.Timer(
            max(0.01, float(delay)),
            callback,
            args=(call_id, token),
        )
        timer.daemon = True
        timer.name = name
        self._timers[call_id] = timer
        timer.start()
        return timer

    def _schedule_ttl_locked(self, call, cfg=None):
        """Watchdog неактивного answered-звонка (call_ttl_seconds)."""

        if not isinstance(call, dict) or call.get("state") != "answered":
            return
        if cfg is None:
            cfg = calls_config()
        ttl = max(10, min(3600, int(cfg.get("call_ttl_seconds", 120))))
        call_id = str(call.get("id") or "")
        self._schedule_timer_locked(
            call_id,
            ttl,
            f"JARVIS-CallTtl-{call_id}",
            self._ttl_timeout,
        )

    def _finish_locked(self, call, state, publish=True, by=""):
        if call is None or call.get("state") in TERMINAL_STATES:
            return self._current
        call["state"] = state
        if by:
            call["answered_by"] = by
        call_id = str(call.get("id", ""))
        self._cancel_timer_locked(call_id)
        self._abort_pending_replies_locked(call_id)
        self._timer_gen.pop(call_id, None)
        self._voice_sessions.pop(call_id, None)
        self._revision_bump_locked()
        if publish:
            self._publish_locked("call_ended", call)
        return self._current

    def _ring_timeout(self, call_id, token=None):
        with self._lock:
            if token is not None and self._timer_gen.get(call_id) != token:
                return
            call = self._history.get(call_id)
            if call is not self._current:
                return
            if call.get("state") != "ringing":
                return
            self._finish_locked(call, "missed", publish=True)
            pending = self._take_pending_events_locked()
        self._flush_pending(pending)
        log.info(f"[CALL] Звонок {call_id} пропущен (таймаут).")

    def _ttl_timeout(self, call_id, token=None):
        with self._lock:
            if token is not None and self._timer_gen.get(call_id) != token:
                return
            call = self._history.get(call_id)
            if call is not self._current:
                return
            if call.get("state") != "answered":
                return
            self._finish_locked(call, "ended", publish=True)
            pending = self._take_pending_events_locked()
        self._flush_pending(pending)
        log.info(
            f"[CALL] Звонок {call_id} завершён по неактивности "
            "(call_ttl_seconds)."
        )

    def _match_call_locked(self, call_id):
        if self._current is None:
            return None
        if call_id and str(call_id) != self._current.get("id"):
            return None
        return self._current

    def answer_call(self, call_id=None, by="desktop"):
        speak_text = ""
        target_id = ""
        cfg = calls_config()
        with self._lock:
            call = self._match_call_locked(call_id)
            if call is None:
                return None
            if call.get("state") == "ringing":
                call["state"] = "answered"
                call["answered_by"] = str(by or "desktop")
                self._cancel_timer_locked(call["id"])
                self._schedule_ttl_locked(call, cfg)
                self._revision_bump_locked()
                self._publish_locked("call_answered", call)
            result = self.public_call(call)
            if call.get("state") == "answered" and str(by) == "desktop":
                speak_text = str(call.get("text") or "")
                target_id = str(call["id"])
            pending = self._take_pending_events_locked()
        self._flush_pending(pending)
        if speak_text and target_id:
            threading.Thread(
                target=self._speak_and_finish,
                args=(target_id, speak_text),
                name=f"JARVIS-CallSpeak-{target_id}",
                daemon=True,
            ).start()
        return result

    def _speak_and_finish(self, call_id, text):
        spoke = False
        try:
            from app.main import speak_text_now

            spoke = bool(speak_text_now(text))
        except Exception as error:
            log.info(
                f"[CALL] Озвучка на ПК не удалась: "
                f"{type(error).__name__}: {error}"
            )
        if not spoke:
            time.sleep(1.0)
        self.end_call(call_id, by="desktop")

    def decline_call(self, call_id=None, by=""):
        with self._lock:
            call = self._match_call_locked(call_id)
            if call is None:
                return None
            if call.get("state") == "ringing":
                self._finish_locked(call, "declined", publish=True, by=by)
            pending = self._take_pending_events_locked()
            result = self.public_call(call)
        self._flush_pending(pending)
        return result

    def end_call(self, call_id=None, by=""):
        with self._lock:
            call = self._match_call_locked(call_id)
            if call is None:
                return None
            if call.get("state") in ACTIVE_STATES:
                self._finish_locked(call, "ended", publish=True, by=by)
            pending = self._take_pending_events_locked()
            result = self.public_call(call)
        self._flush_pending(pending)
        return result

    def miss_call(self, call_id=None):
        with self._lock:
            call = self._match_call_locked(call_id)
            if call is None:
                return None
            if call.get("state") == "ringing":
                self._finish_locked(call, "missed", publish=True)
            pending = self._take_pending_events_locked()
            result = self.public_call(call)
        self._flush_pending(pending)
        return result

    def ack_call(self, call_id, action, by="android"):
        action = str(action or "").strip().lower()
        if action in {"answered", "answer"}:
            return self.answer_call(call_id, by=by)
        if action in {"declined", "decline", "rejected"}:
            return self.decline_call(call_id, by=by)
        if action in {"missed", "timeout"}:
            return self.miss_call(call_id)
        if action in {"ended", "end", "hangup"}:
            return self.end_call(call_id, by=by)
        raise ValueError(f"Неизвестное действие звонка: {action}")

    # ------------------------------------------------------------------
    # Уведомления и триггеры
    # ------------------------------------------------------------------

    def should_call_for_task(self, task, status):
        if not isinstance(task, dict) or status not in {"done", "failed"}:
            return False
        cfg = calls_config()
        if not cfg.get("enabled"):
            return False
        meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        if meta.get("call_on_finish"):
            return True
        if task.get("kind") == "background":
            if status == "done":
                return bool(cfg.get("on_task_done"))
            if status == "failed":
                return bool(cfg.get("on_task_failed"))
        return False

    def notify_task(self, task, status, detail=""):
        """Вызывается TaskManager при done/failed. Возвращает True, если звонок создан."""

        if not self.should_call_for_task(task, status):
            return False
        cfg = calls_config()
        text = build_call_text(task, status, detail, cfg)
        reason = "task_done" if status == "done" else "task_failed"
        title = _short_title(task.get("title") if isinstance(task, dict) else "")
        call = self.create_call(
            title=title,
            text=text,
            reason=reason,
            force=False,
            task_id=str(task.get("id") or ""),
        )
        return call is not None

    def notify_text(self, title, text, reason="manual", force=False):
        if not str(title or "").strip():
            raw = _raw_config()
            title = f"Звонок от {_default_character_name(raw)}"
        return self.create_call(
            title=title,
            text=text,
            reason=reason,
            force=force,
        )

    def notify_schedule(self, message):
        cfg = calls_config()
        if not cfg.get("enabled") or not cfg.get("on_schedule_done"):
            return None
        text = _clean_speech(message)
        if not text:
            return None
        return self.create_call(
            title="Задание планировщика",
            text=text,
            reason="schedule_done",
            force=False,
        )

    def call_me(self, message=""):
        raw = _raw_config()
        cfg = calls_config(raw)
        if not cfg.get("enabled"):
            return None
        pconf = _persona_config(raw)
        text = _clean_speech(message) or persona.call_greeting(pconf)
        return self.create_call(
            title=f"Звонок от {pconf['name']}",
            text=text,
            reason="manual",
            force=False,
        )

    def reset(self):
        previous = None
        aborts = []
        with self._lock:
            if self._current is not None and self._current.get(
                "state"
            ) in ACTIVE_STATES:
                previous = self.public_call(self._current)
            for timer in list(self._timers.values()):
                try:
                    timer.cancel()
                except Exception:
                    pass
            self._timers.clear()
            self._timer_gen.clear()
            for callbacks in self._pending_replies.values():
                aborts.extend(callbacks)
            self._pending_replies.clear()
            self._current = None
            self._history.clear()
            self._order.clear()
            self._revision = 0
            self._pending_ui_events = []
            self._voice_sessions.clear()
            self._tts_entries.clear()
            # Будим long-poll'ы: клиенты со старым after должны сразу
            # получить новый revision, а не ждать таймаута.
            self._condition.notify_all()
        for abort in aborts:
            try:
                abort()
            except Exception:
                pass
        if previous is not None:
            _notify_event_listeners("call_ended", previous, False)


_SERVICE = None
_SERVICE_LOCK = threading.Lock()


def get_call_service():
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = CallService()
        return _SERVICE


def reset_call_service():
    """Сброс singleton (для тестов и перезапуска)."""

    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is not None:
            _SERVICE.reset()
        _SERVICE = None
    return _SERVICE


def create_call(*args, **kwargs):
    return get_call_service().create_call(*args, **kwargs)


def notify_task(task, status, detail=""):
    return get_call_service().notify_task(task, status, detail)


def notify_text(title, text, reason="manual", force=False):
    return get_call_service().notify_text(title, text, reason=reason, force=force)


def start_outgoing_call(by="android", text=""):
    return get_call_service().start_outgoing_call(by=by, text=text)


def process_voice_turn(call_id, text):
    return get_call_service().process_voice_turn(call_id, text)


def get_tts_entry(turn_id):
    return get_call_service().get_tts_entry(turn_id)


def iter_tts_chunks(text, raw):
    return get_call_service().iter_tts_chunks(text, raw)


def notify_schedule(message):
    return get_call_service().notify_schedule(message)


def schedule_reminder(delay_seconds, message="", title="Звонок-напоминание"):
    return schedule_call(delay_seconds, message, title=title)


def current_call(include_terminal=False):
    return get_call_service().current_call(include_terminal=include_terminal)


def snapshot():
    return get_call_service().snapshot()


def state_payload():
    return get_call_service().state_payload()


def wait_for_change(after_revision=None, timeout=25.0, stop_event=None):
    return get_call_service().wait_for_change(
        after_revision,
        timeout=timeout,
        stop_event=stop_event,
    )


def ack_call(call_id, action, by="android"):
    return get_call_service().ack_call(call_id, action, by=by)


def answer_call(call_id=None, by="desktop"):
    return get_call_service().answer_call(call_id, by=by)


def decline_call(call_id=None, by=""):
    return get_call_service().decline_call(call_id, by=by)


def end_call(call_id=None, by=""):
    return get_call_service().end_call(call_id, by=by)


def audio_path(call_id):
    return get_call_service().audio_path(call_id)
