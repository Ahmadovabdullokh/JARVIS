import collections
import contextlib
import itertools
import queue
import threading
import time
import traceback

from dotenv import load_dotenv

from app import call_service, characters, commands, performance, persona
from app import config as config_module
from app.commands import handle_command
from app.config import (
    code_backend_uses_copilot,
    get_code_backend,
    get_code_config,
    get_code_llm_config,
    get_groq_config,
    get_llm_config,
    get_persona_config,
    get_tts_config,
    get_wake_config,
)
from app.context import build_context
from app.listener import VoiceListener
from app.llm_client import LLMClient
from app.logging import get_logger
from app.memory import Memory
from app.observability import tracer
from app.paths import BASE_DIR, ensure_runtime_dirs
from app.pc_agent import PCAgent, is_camera_question
from app.projects import (
    format_project_error,
    resolve_project_reference,
)
from app.scheduler import get_scheduler
from app.sessions import SessionStore
from app.status import set_status
from app.tts import TTS
from app.utils import safe_print
from app.voice_normalizer import process_voice_text

log = get_logger(__name__)

_COMMAND_QUEUE: queue.Queue = queue.Queue()
_UI_EVENTS: collections.deque = collections.deque(maxlen=20000)
_UI_EVENT_SEQ = itertools.count(1)
_UI_EVENTS_LOCK = threading.Lock()
# Последний seq, вытесненный из кольцевого буфера _UI_EVENTS (не из-за
# коалесинга assistant_partial, а из-за переполнения maxlen).
_UI_EVENTS_WATERMARK = 0
# _STOP_EVENT останавливает главный цикл приложения (выход/завершение).
# Для кнопки «Аварийная остановка» используется отдельный токен текущей
# команды: после остановки следующая команда снова работает.
_STOP_EVENT = threading.Event()
_COMMAND_CANCEL_LOCK = threading.Lock()
_COMMAND_CANCEL = threading.Event()
_UI_EVENT_BATCH_LIMIT = 500
_ACTIVE_AGENT = None
_ACTIVE_LLM = None
_LISTENER = None
_MIC_ENABLED = True
_CALL_MIC_MUTED = False
_CALL_MIC_LOCK = threading.RLock()
_TRANSCRIPT_PREVIEW = False
_SPEAK_TEXT = True
_BARGE_IN = False
_CHAT_MODE = "tasks"
_TTS = None

CHAT_MODES = ("chat", "tasks", "code")


class _CancelSignal:
    """Сигнал отмены: срабатывает при выходе из приложения или STOP."""

    def is_set(self) -> bool:
        if _STOP_EVENT.is_set():
            return True
        with _COMMAND_CANCEL_LOCK:
            return _COMMAND_CANCEL.is_set()

    def wait(self, timeout=None) -> bool:
        deadline = (
            None
            if timeout is None
            else time.monotonic() + max(0.0, float(timeout))
        )
        while not self.is_set():
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.05, remaining))
            else:
                time.sleep(0.05)
        return True


_CANCEL_SIGNAL = _CancelSignal()


def _begin_command_cancel(event=None) -> threading.Event:
    """Выдаёт новый токен отмены для очередной команды.

    Если у команды есть собственный ``cancel_event`` (мини-ассистент),
    он и становится токеном: отмена задачи останавливает LLM и
    инструменты, а STOP/выход тоже выставляют этот event.
    """

    global _COMMAND_CANCEL
    with _COMMAND_CANCEL_LOCK:
        if isinstance(event, threading.Event):
            _COMMAND_CANCEL = event
        else:
            _COMMAND_CANCEL = threading.Event()
        return _COMMAND_CANCEL


def cancel_current_command() -> None:
    """Отменяет только текущую выполняемую команду (не весь JARVIS)."""

    with _COMMAND_CANCEL_LOCK:
        _COMMAND_CANCEL.set()


def _abort_reply_callback(callback) -> None:
    """Завершает ожидание ответа у отменённой команды."""

    if callback is None:
        return
    abort = getattr(callback, "abort", None)
    try:
        if callable(abort):
            abort()
        else:
            callback("")
    except Exception:
        pass


_PLANNING_MARKERS = (
    "затем",
    "потом",
    "после",
    "сначала",
    "а также",
    "и ещё",
    "и еще",
)


def needs_category_planning(text: str) -> bool:
    """Эвристика: нужен ли отдельный LLM-вызов планировщика категорий.

    Короткие однозначные запросы обслуживаются подсказками
    (hinted_tools) без лишнего сетевого раунда — это экономит заметное
    время на слабом канале/ПК.
    """

    words = str(text or "").split()
    if len(words) >= 6:
        return True
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in _PLANNING_MARKERS)


def submit_chat_message(
    text: str,
    mode: str | None = None,
    on_reply=None,
    source: str = "chat",
    meta: dict | None = None,
) -> bool:
    """Ставит сообщение в очередь главного цикла.

    ``source`` = "chat" (обычный чат), "call" (реплика из живого звонка)
    или "voice" (микрофон ПК). Для "call" ответ не озвучивается на ПК:
    его проигрывает телефон.

    ``meta`` несёт служебные поля (``call_id``, ``cancel_event`` или
    ``cancelled``) — по ним главный цикл отбрасывает устаревшие реплики
    звонка и отменённые задачи мини-ассистента. Без ``meta`` формат
    элемента очереди прежний (кортеж из 3–4 полей).
    """

    text = str(text).strip()
    if not text:
        return False
    if meta is None and on_reply is not None:
        # call_service и мини-ассистент помечают callback атрибутами,
        # чтобы не менять сигнатуру submit_chat_message.
        derived = {}
        call_id = str(getattr(on_reply, "call_id", "") or "").strip()
        if call_id:
            derived["call_id"] = call_id
        cancel_event = getattr(on_reply, "cancel_event", None)
        if isinstance(cancel_event, threading.Event):
            derived["cancel_event"] = cancel_event
        if derived:
            meta = derived
    item: tuple = (str(source or "chat"), text, get_chat_mode(mode))
    if on_reply is not None:
        item = (*item, on_reply)
    if meta:
        if len(item) == 3:
            item = (*item, None)
        item = (*item, dict(meta))
    _COMMAND_QUEUE.put(item)
    return True


def announce(text: str) -> bool:
    """Ставит короткое голосовое объявление в очередь JARVIS."""

    text = str(text).strip()
    if not text:
        return False
    _COMMAND_QUEUE.put(("announce", text))
    return True


def stop_speaking() -> bool:
    """Немедленно останавливает текущую речь, не завершая ассистента."""

    tts = _TTS
    if tts is None:
        return False
    try:
        tts.stop()
        return True
    except Exception:
        return False


def get_chat_mode(mode: str | None = None) -> str:
    normalized = str(mode or _CHAT_MODE).strip().lower()
    return normalized if normalized in CHAT_MODES else "tasks"


def set_chat_mode(mode: str) -> str:
    global _CHAT_MODE
    _CHAT_MODE = get_chat_mode(mode)
    return _CHAT_MODE


def get_listener():
    return _LISTENER


def get_agent():
    """Активный PCAgent (или None, если backend ещё не запущен)."""

    return _ACTIVE_AGENT


def get_llm():
    """Активный LLMClient (или None)."""

    return _ACTIVE_LLM


def assistant_running() -> bool:
    """Запущен ли главный цикл JARVIS и готов ли агент ПК.

    Живой звонок использует обычного агента только когда цикл реально
    работает; иначе остаётся голосовой фолбэк без инструментов.
    """

    return _ACTIVE_AGENT is not None and not _STOP_EVENT.is_set()


def ui_events_bounds():
    """Возвращает (самый старый seq, самый новый seq) буфера событий."""

    with _UI_EVENTS_LOCK:
        if not _UI_EVENTS:
            return 0, 0
        return _UI_EVENTS[0][0], _UI_EVENTS[-1][0]


def cancel_running_tasks() -> bool:
    """Отменяет задачи агента, не останавливая основной цикл JARVIS."""

    agent = _ACTIVE_AGENT
    if agent is None:
        return False
    try:
        agent.tasks.cancel_all()
        return True
    except Exception as error:
        log.info(
            "[JARVIS] Не удалось отменить задачи: %s: %s",
            type(error).__name__,
            error,
        )
        return False


def speak_text_now(text: str) -> bool:
    """Озвучивает короткий текст из мини-ассистента."""

    value = str(text or "").strip()
    tts = _TTS
    if not value or tts is None:
        return False
    try:
        tts.speak(value)
        return True
    except Exception as error:
        log.info(
            "[JARVIS] Озвучка не удалась: %s: %s",
            type(error).__name__,
            error,
        )
        return False


def shutdown_screen_assistant() -> None:
    try:
        from app.screen_assistant import get_screen_assistant

        get_screen_assistant().stop()
    except Exception:
        pass


def microphone_enabled() -> bool:
    return bool(_MIC_ENABLED and not _CALL_MIC_MUTED)


def _apply_microphone_listener_state() -> bool:
    """Приводит listener/статус к итоговому состоянию микрофона."""

    effective = microphone_enabled()
    listener = _LISTENER
    if listener is not None:
        try:
            listener.mic_disabled = not effective
            if not effective:
                listener.close_meter()
        except Exception:
            pass
    set_status("listening" if effective else "mic_off")
    return effective


def set_microphone_enabled(enabled: bool) -> bool:
    """Включает/выключает прослушивание микрофона.

    Полезно в шумной комнате: JARVIS перестаёт записывать звук, но
    текстовый чат и озвучка ответов продолжают работать. Во время
    активного звонка микрофон ПК принудительно выключен.
    """
    global _MIC_ENABLED

    requested = bool(enabled)
    with _CALL_MIC_LOCK:
        if _CALL_MIC_MUTED and requested:
            effective = _apply_microphone_listener_state()
            publish_ui_event(
                "system",
                "Микрофон отключён на время звонка.",
            )
            return effective
        _MIC_ENABLED = requested
        effective = _apply_microphone_listener_state()
        publish_ui_event(
            "system",
            "Микрофон включён."
            if effective
            else "Микрофон выключен: JARVIS не слушает комнату.",
        )
        return effective


def call_microphone_muted() -> bool:
    return bool(_CALL_MIC_MUTED)


def set_call_microphone_muted(muted: bool) -> bool:
    """Выключает микрофон ПК на время звонка и возвращает его после.

    Пользовательская настройка ``_MIC_ENABLED`` не теряется: если до
    звонка микрофон был выключен вручную, после звонка он останется
    выключенным. Пока звонок активен, включить микрофон нельзя.
    """
    global _CALL_MIC_MUTED

    muted = bool(muted)
    with _CALL_MIC_LOCK:
        changed = _CALL_MIC_MUTED != muted
        _CALL_MIC_MUTED = muted
        effective = _apply_microphone_listener_state()
        if changed:
            if muted:
                if _MIC_ENABLED:
                    publish_ui_event(
                        "system",
                        "Звонок: микрофон ПК отключён.",
                    )
                else:
                    publish_ui_event(
                        "system",
                        "Звонок: микрофон ПК остаётся выключенным.",
                    )
                # Локальная озвучка ПК не должна попадать в микрофон
                # телефона во время разговора.
                tts = _TTS
                if tts is not None:
                    try:
                        tts.stop()
                    except Exception:
                        pass
            elif _MIC_ENABLED and effective:
                publish_ui_event(
                    "system",
                    "Звонок завершён: микрофон ПК снова включён.",
                )
            else:
                publish_ui_event(
                    "system",
                    "Звонок завершён: микрофон ПК выключен.",
                )
        return effective


def toggle_microphone() -> bool:
    return set_microphone_enabled(not microphone_enabled())


def _on_call_service_event(_event_type, _call, active=False):
    set_call_microphone_muted(bool(active))


@contextlib.contextmanager
def _call_auto_confirm(safety, enabled):
    """Автоподтверждение только на время LLM-вызова реплики звонка."""

    previous = None
    if enabled and safety is not None:
        try:
            previous = safety.set_auto_confirm(True)
        except Exception:
            previous = None
    try:
        yield
    finally:
        if previous is not None:
            try:
                safety.set_auto_confirm(previous)
            except Exception:
                pass


def transcript_preview_enabled():
    return _TRANSCRIPT_PREVIEW


def set_transcript_preview(enabled: bool) -> None:
    global _TRANSCRIPT_PREVIEW
    _TRANSCRIPT_PREVIEW = bool(enabled)


def speak_text_enabled():
    return _SPEAK_TEXT


def set_speak_text(enabled: bool) -> None:
    global _SPEAK_TEXT
    _SPEAK_TEXT = bool(enabled)


def set_barge_in(enabled: bool) -> None:
    global _BARGE_IN
    _BARGE_IN = bool(enabled)


def get_task_snapshot():
    if _ACTIVE_AGENT is None:
        return []
    try:
        return _ACTIVE_AGENT.tasks.summary(limit=50)
    except Exception:
        return []


def cancel_task(task_id) -> bool:
    if _ACTIVE_AGENT is None:
        return False
    try:
        _ACTIVE_AGENT.tasks.cancel(task_id)
        return True
    except Exception:
        return False


def camera_look(question: str = "") -> dict:
    """Описывает кадр с активной камеры (телефон/ПК) через Groq Vision."""

    if _ACTIVE_AGENT is None:
        raise RuntimeError("JARVIS ещё не запущен.")
    text = _ACTIVE_AGENT.look_at_camera(question)
    return {"text": text}


def publish_ui_event(event_type: str, payload) -> None:
    global _UI_EVENTS_WATERMARK
    with _UI_EVENTS_LOCK:
        seq = next(_UI_EVENT_SEQ)
        if seq <= _UI_EVENTS_WATERMARK:
            # Счётчик seq сбросили (тесты/перезапуск): старый watermark
            # не должен выглядеть как потерянные события.
            _UI_EVENTS_WATERMARK = 0
        if event_type == "assistant_partial":
            # Частичный ответ — снимок одного и того же сообщения.
            # Храним только последний, иначе длинная стриминговая
            # выдача копит тысячи почти одинаковых строк.
            for offset, item in enumerate(reversed(_UI_EVENTS)):
                if item[1] == "assistant_partial":
                    del _UI_EVENTS[len(_UI_EVENTS) - 1 - offset]
                    break
        maxlen = getattr(_UI_EVENTS, "maxlen", None)
        if (
            maxlen
            and len(_UI_EVENTS) >= maxlen
            and _UI_EVENTS
        ):
            evicted = int(_UI_EVENTS[0][0])
            if evicted > _UI_EVENTS_WATERMARK:
                _UI_EVENTS_WATERMARK = evicted
        _UI_EVENTS.append((seq, event_type, payload))


def drain_ui_events(after_seq: int = 0, limit: int = _UI_EVENT_BATCH_LIMIT):
    """Возвращает события с seq > after_seq как (seq, type, payload).

    Очередь не очищается: каждый потребитель (HUD на ПК, мобильный
    клиент) хранит свой курсор и получает все события. События
    упорядочены по seq, поэтому скан идёт с конца и останавливается
    на курсоре — опрос у хвоста стоит O(новых событий), а не O(20к).

    За один вызов отдаётся не больше ``limit`` самых старых непрочитанных
    событий: остальные клиент заберёт следующим poll'ом (курсор сдвинется).
    Если кольцевой буфер уже вытеснил события после курсора, первым идёт
    служебный маркер ``events_gap`` — клиент понимает, что часть событий
    потеряна, и обновляет снимок состояния.
    """

    try:
        after = int(after_seq or 0)
    except (TypeError, ValueError):
        after = 0
    limit = max(1, int(limit or _UI_EVENT_BATCH_LIMIT))
    with _UI_EVENTS_LOCK:
        if not _UI_EVENTS:
            return []
        first_seq = int(_UI_EVENTS[0][0])
        watermark = int(_UI_EVENTS_WATERMARK or 0)
        recent = []
        for seq, event_type, payload in reversed(_UI_EVENTS):
            if seq <= after:
                break
            recent.append((seq, event_type, payload))
        recent.reverse()
    # Потерей считаем только вытеснение из кольца (watermark), а не
    # пропуски seq из-за коалесинга assistant_partial.
    gap_skipped = 0
    if watermark > after:
        gap_skipped = max(0, min(watermark, first_seq - 1) - after)
    if gap_skipped:
        marker = (
            first_seq - 1,
            "events_gap",
            {
                "after": after,
                "oldest": first_seq,
                "skipped": gap_skipped,
            },
        )
        if limit <= 1:
            return [marker]
        return [marker, *recent[: limit - 1]]
    return recent[:limit]


def stop_assistant(emergency: bool = False) -> None:
    if emergency:
        # «Аварийная остановка» отменяет текущую команду и фоновые
        # задачи, но не выключает JARVIS: следующая команда должна
        # снова работать без перезапуска приложения.
        cancel_current_command()
    else:
        _STOP_EVENT.set()
        cancel_current_command()
    try:
        from app.screen_assistant import get_screen_assistant

        get_screen_assistant().cancel()
    except Exception:
        pass
    # Снимаем ещё не выполненные команды; ожидающие ответа callback'и
    # (звонок, мини-окно) должны завершиться сразу, а не ждать таймаут.
    while True:
        try:
            item = _COMMAND_QUEUE.get_nowait()
        except queue.Empty:
            break
        meta = item[4] if len(item) > 4 and isinstance(item[4], dict) else {}
        if isinstance(meta.get("cancel_event"), threading.Event):
            meta["cancel_event"].set()
        on_reply = item[3] if len(item) > 3 else None
        _abort_reply_callback(on_reply)
    if emergency:
        try:
            from app import notifier

            notifier.notify(
                "🛑 JARVIS: аварийная остановка — инструменты и задачи "
                "остановлены.",
                kind="errors",
            )
        except Exception:
            pass
    if _ACTIVE_AGENT is not None:
        try:
            _ACTIVE_AGENT.safety.stop()
        except Exception:
            pass
        try:
            _ACTIVE_AGENT.tasks.cancel_all()
        except Exception:
            pass
        try:
            # Отложенные записи журнала не должны потеряться при остановке.
            _ACTIVE_AGENT.tasks.flush()
        except Exception:
            pass
    listener = _LISTENER
    if listener is not None:
        try:
            listener.close_meter()
        except Exception:
            pass


def get_command_catalog(pc_agent: PCAgent) -> list[dict]:
    disabled: set = getattr(pc_agent, "_disabled_legacy_tools", set())
    catalog = [
        item
        for item in pc_agent.get_tools()
        if item.get("function", {}).get("name") not in disabled
    ]
    seen = {
        item.get("function", {}).get("name")
        for item in catalog
    }
    for item in pc_agent.registry.schemas():
        name = item.get("function", {}).get("name")
        if name and name not in seen:
            seen.add(name)
            catalog.append(item)

    local_commands = [
        ("local_time", "Сказать текущее время."),
        ("local_date", "Назвать сегодняшнюю дату."),
        ("remember_fact", "Запомнить факт: «запомни, что …»."),
        ("recall_memory", "Показать, что JARVIS помнит."),
        ("exit_assistant", "Завершить работу JARVIS."),
    ]
    catalog.extend(
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
            },
        }
        for name, description in local_commands
    )
    return catalog


# ============================================================
# CONFIG
# ============================================================

def load_config() -> dict:
    """Загружает конфигурацию через app.config (fallback на example)."""
    return config_module.load_config(dotenv_loader=load_dotenv)


# ============================================================
# VOICE NORMALIZATION
# ============================================================

def normalize_voice_text(text: str, wake_words=None):
    """
    Возвращает (текст без обращения, было ли обращение «Джарвис»).
    """

    if not text:
        return "", False

    try:
        result = process_voice_text(text, wake_words=wake_words)

        if isinstance(result, tuple):
            normalized = result[0] if result else ""
            has_wake_word = bool(result[1]) if len(result) > 1 else False
        else:
            normalized = result
            has_wake_word = False

        if normalized is None:
            return "", has_wake_word

        return str(normalized).strip(), has_wake_word

    except Exception as error:
        log.info(
            f"[NORMALIZER ERROR] "
            f"{type(error).__name__}: {error}"
        )

        return text.strip(), False


# ============================================================
# SPEECH
# ============================================================

def _speak_with_barge_in(tts: TTS, text: str) -> bool:
    """Озвучивает текст; при включённом voice_barge_in слушает
    микрофон и прерывает речь, если пользователь заговорил.

    Без наушников динамики TTS попадают в микрофон, поэтому
    срабатывание требует повышенного порога и серии замеров.
    """

    if not _BARGE_IN or _LISTENER is None:
        return tts.speak(text)

    result = {}
    done = threading.Event()

    def worker():
        try:
            result["ok"] = tts.speak(text)
        except Exception as error:
            result["error"] = error
        finally:
            done.set()

    threading.Thread(
        target=worker,
        name="JARVIS-TTS",
        daemon=True,
    ).start()

    threshold_base = (
        _LISTENER.threshold_for(_LISTENER.noise_floor)
        if hasattr(_LISTENER, "threshold_for")
        else 0.02
    )
    trigger_level = max(threshold_base * 4.0, 0.03)
    hits = 0

    while not done.wait(timeout=0.25):
        try:
            level = _LISTENER.measure_level(0.2)
        except Exception:
            level = 0.0
        if level >= trigger_level:
            hits += 1
            if hits >= 3:
                log.info(
                    f"[BARGE-IN] Речь пользователя поверх TTS "
                    f"(level={level:.4f}), прерываю озвучку."
                )
                tts.stop()
                break
        else:
            hits = max(0, hits - 1)

    if not done.wait(timeout=15):
        try:
            tts.stop()
        except Exception:
            pass
        # Это не таймаут ожидания _speak_lock (тот приходит из
        # TTS.speak как TimeoutError и означает «занято»), а зависший
        # поток озвучки после barge-in.
        raise RuntimeError("озвучка не завершилась за 15 c")
    if "error" in result:
        raise result["error"]
    return bool(result.get("ok", False))


def speak(tts: TTS, text: str) -> bool:
    """
    Озвучивает текст и обновляет статус анимации.
    Возвращает False, если облачная озвучка недоступна.
    """

    text = str(text).strip()

    if not text:
        return True

    if len(text) > 1500:
        text = text[:1500].rstrip() + "…"

    set_status("speaking")

    try:
        ok = _speak_with_barge_in(tts, text)
        if not ok:
            publish_ui_event(
                "error",
                "Edge TTS недоступен. Проверьте подключение к сети, сэр.",
            )
        return bool(ok)

    except TimeoutError:
        log.info("[SPEECH] Озвучка занята предыдущей репликой.")
        publish_ui_event(
            "system",
            "Озвучка занята предыдущей репликой — пропускаю.",
        )
        return False

    except Exception as error:
        log.info(
            f"[SPEECH ERROR] "
            f"{type(error).__name__}: {error}"
        )
        publish_ui_event(
            "error",
            f"Ошибка озвучки: {error}",
        )
        return False

    finally:
        set_status("ready")


# ============================================================
# INITIALIZATION
# ============================================================

def initialize():
    """
    Создаёт необходимые компоненты JARVIS.
    """

    set_status("starting")
    ensure_runtime_dirs()
    # Сбрасываем флаг завершения до создания компонентов: аварийная
    # остановка во время инициализации не должна теряться.
    _STOP_EVENT.clear()
    _begin_command_cancel()

    config = load_config()
    set_chat_mode(str(config.get("chat_mode", "tasks")))
    groq_config = get_groq_config(config)
    llm_config = get_llm_config(config)
    tts_config = get_tts_config(config)
    persona_config = get_persona_config(config)
    wake_config = get_wake_config(config)

    api_key = groq_config["api_key"]
    stt_local_model = str(config.get("stt_local_model", "")).strip()

    if not api_key and not stt_local_model:
        log.info(
            "[JARVIS] Голосовой ввод отключён: нет GROQ_API_KEY "
            "и локальной STT-модели. Чат и режим кода остаются "
            "доступны."
        )

    if not llm_config["api_key"] and not llm_config["base_url"]:
        provider_env = {
            "opencode": "OPENCODE_API_KEY",
            "groq": "GROQ_API_KEY",
        }.get(llm_config["provider"], "DEEPSEEK_API_KEY")
        log.info(
            f"[JARVIS] LLM отключена: укажите {provider_env} "
            "в .env."
        )

    log.info("[JARVIS] Инициализация компонентов...")
    log.info(
        f"[JARVIS] LLM: {llm_config['provider']} / "
        f"{llm_config['model']}"
    )
    perf = performance.profile()
    log.info(
        f"[PERF] tier={perf['tier']} cores={perf['cores']} "
        f"threads={perf['threads']} ram={perf['ram_gb']} ГБ"
    )

    # Распознавание речи
    listener = VoiceListener(
        api_key=api_key,
        sample_rate=groq_config["sample_rate"],
        silence_threshold=groq_config["silence_threshold"],
        min_speech_seconds=groq_config["min_speech_seconds"],
        max_speech_seconds=groq_config["max_speech_seconds"],
        silence_duration=groq_config["silence_duration"],
        initial_silence_seconds=groq_config[
            "initial_silence_seconds"
        ],
        noise_adapt_k=groq_config["noise_adapt_k"],
        noise_max_ratio=groq_config["noise_max_ratio"],
        language=groq_config["language"],
        model=groq_config["stt_model"],
        prompt=groq_config["stt_prompt"],
        local_model=stt_local_model,
        local_device=str(config.get("stt_local_device", "cpu")),
        local_compute_type=str(
            config.get("stt_local_compute_type", "int8")
        ),
    )

    global _LISTENER
    _LISTENER = listener
    try:
        listener.mic_disabled = not microphone_enabled()
    except Exception:
        pass
    set_transcript_preview(bool(config.get("transcript_preview", False)))
    set_speak_text(bool(config.get("speak_text", True)))
    set_barge_in(bool(config.get("voice_barge_in", False)))

    # Синтез речи
    tts = TTS(
        rate=tts_config["rate"],
        voice=tts_config["voice"],
        pitch=tts_config["pitch"],
        voices=tts_config["voices"],
        offline_fallback=bool(
            config.get("tts_offline_fallback", True)
        ),
        output_device=tts_config.get("output_device"),
        stream_sentences=bool(
            tts_config.get("stream_sentences", True)
        ),
        gender=tts_config.get("gender", "male"),
        fallback_voices=tts_config.get("fallback_voices"),
    )

    # Управление компьютером
    pc_agent = PCAgent(
        api_key=api_key,
        vision_model=groq_config["vision_model"],
        config=config,
    )

    # Долговременная память
    memory = Memory(
        max_facts=int(config.get("memory_size", 50)),
    )
    pc_agent.memory = memory
    pc_agent.registry.context.memory = memory
    pc_agent.registry.context.cancel_event = _CANCEL_SIGNAL
    pc_agent.safety.resume()

    global _ACTIVE_AGENT
    _ACTIVE_AGENT = pc_agent
    pc_agent.registry.context.publish = publish_ui_event
    pc_agent.code_state.set_publisher(
        lambda payload: publish_ui_event("code_state", payload)
    )

    # Языковая модель
    agent_config = (
        config.get("agent", {})
        if isinstance(config.get("agent"), dict)
        else {}
    )
    session_store = SessionStore()
    session_id = (
        session_store.latest_session_id()
        or session_store.create_session("JARVIS")
    )
    llm_available = bool(
        llm_config["api_key"]
        or llm_config["base_url"]
        or llm_config["provider"] == "ollama"
    )
    global _ACTIVE_LLM
    llm = LLMClient(
        use_llm=llm_config["enabled"] and llm_available,
        api_key=llm_config["api_key"],
        model=llm_config["model"],
        max_history=int(llm_config["session_history"]),
        max_tokens=int(agent_config.get("max_tokens", 3000)),
        tool_result_limit=int(
            agent_config.get("tool_result_limit", 12000)
        ),
        on_event=lambda event, payload: publish_ui_event(
            f"llm_{event}",
            payload,
        ),
        cancel_event=_CANCEL_SIGNAL,
        max_retries=int(llm_config["max_retries"]),
        retry_backoff=float(llm_config["retry_backoff"]),
        session_store=session_store,
        session_id=session_id,
        provider=llm_config["provider"],
        base_url=llm_config["base_url"] or None,
        fallback_base_url=(
            llm_config["fallback_base_url"] or None
        ),
        fallback_model=llm_config["fallback_model"],
        fallback_api_key=llm_config["fallback_api_key"],
        parallel_tool_calls=bool(
            llm_config["parallel_tool_calls"]
            or agent_config.get("parallel_tool_calls", False)
        ),
        tracer=tracer(),
        untrusted_tool_names=pc_agent.untrusted_tools,
        request_timeout=llm_config["request_timeout"],
    )
    _ACTIVE_LLM = llm

    def announce(message: str) -> None:
        _COMMAND_QUEUE.put(("announce", message))

    def scheduler_notify(message: str) -> None:
        announce(message)
        try:
            call_service.notify_schedule(message)
        except Exception as error:
            log.info(
                f"[CALL] Планировщик: {type(error).__name__}: {error}"
            )

    pc_agent.set_announcer(announce)

    def emergency_stop():
        stop_assistant(emergency=True)
        announce("Аварийная остановка выполнена.")

    hotkey_status = pc_agent.safety.start_hotkey_listener(
        on_stop=emergency_stop
    )
    log.info(f"[JARVIS] {hotkey_status}")

    scheduler = get_scheduler().start(
        pc_agent.registry,
        notify=scheduler_notify,
    )
    log.info(
        "[JARVIS] Планировщик: %s заданий.",
        scheduler.get("jobs", 0),
    )

    log.info("[JARVIS] Все компоненты инициализированы.")

    return (
        listener,
        tts,
        pc_agent,
        llm,
        memory,
        persona_config,
        wake_config,
    )


# ============================================================
# CODE MODE — DeepSeek coding agent / GitHub Copilot fallback
# ============================================================

def copilot_backend_available(backend: str) -> bool:
    backend = str(backend or "auto").strip().lower()
    if backend == "vscode":
        return True
    import shutil

    return bool(shutil.which("copilot") or shutil.which("copilot.exe"))


def run_copilot_backend(pc_agent: PCAgent, task: str, trace=None):
    """
    В режиме кода отправляет задачу напрямую GitHub Copilot.

    Возвращает текст результата или None, если нужно
    перейти к резервному ассистенту.
    """

    config = pc_agent.config if isinstance(pc_agent.config, dict) else {}
    code_config = get_code_config(config)

    if not code_config.get("enabled", True):
        return None

    backend = get_code_backend(config)

    if backend not in {"auto", "cli", "vscode"}:
        return None

    if not copilot_backend_available(backend):
        if backend != "cli":
            return None
        return (
            "Копилот CLI не установлен. "
            "Установите его командой npm install -g @github/copilot "
            "и выполните 'copilot' один раз для входа."
        )

    arguments = {
        "task": str(task or ""),
        "timeout": int(code_config.get("timeout", 900)),
        "cli_args": list(code_config.get("cli_args") or []),
    }
    project = str(code_config.get("project") or "").strip()
    if project:
        arguments["project"] = project

    tool = "copilot_vscode_task" if backend == "vscode" else "copilot_cli_task"

    log.info(f"[CODE MODE] Задание уходит в GitHub Copilot ({backend}).")
    if trace is not None:
        try:
            trace.event("copilot_dispatch", backend=backend, tool=tool)
        except Exception:
            pass

    result = pc_agent.registry.execute(tool, arguments)
    result_text = str(result or "").strip()

    failed = (
        result_text.startswith("Ошибка")
        or "не установлен" in result_text.lower()
    )

    if failed:
        message = result_text or "Копилот вернул пустой результат."
        if trace is not None:
            try:
                trace.event("copilot_failed", detail=message[:300])
            except Exception:
                pass
        if backend == "auto" and code_config.get("fallback", True):
            return None
        return message

    if trace is not None:
        try:
            trace.event("copilot_done", result=result_text[:300])
        except Exception:
            pass
    return result_text or "Копилот завершил задание."


# ============================================================
# COMMAND PROCESSING
# ============================================================

def process_command(
    text: str,
    tts: TTS,
    pc_agent: PCAgent,
    llm: LLMClient,
    memory: Memory | None = None,
    persona_config: dict | None = None,
    speak_output: bool = True,
    source: str = "chat",
    mode: str = "tasks",
    on_reply=None,
    code_llm: LLMClient | None = None,
) -> bool:
    """
    Обрабатывает команду.

    Возвращает False, если нужно завершить работу.
    Режимы: chat — просто беседа; tasks — по умолчанию;
    code — инженерный режим для проектов и VS Code.
    """

    mode = get_chat_mode(mode)
    if mode == "code" and code_llm is not None:
        # В режиме кода может использоваться отдельная модель (code.model).
        llm = code_llm
    text = text.strip()

    if not text:
        return True

    # Реплику из звонка озвучивает телефон: на ПК её не дублируем,
    # иначе ответ звучит дважды и попадает в комнату.
    if source == "call":
        speak_output = False

    code_config = get_code_config(pc_agent.config)
    pc_agent.safety.set_autopilot(
        mode == "code" and bool(code_config.get("autopilot", True))
    )

    persona_config = persona_config or persona.normalize_config()
    address = persona_config["address"]
    trace = tracer().start(text, source=source, mode=mode)

    def finish_trace(answer, status="ok"):
        trace.finish(answer, status=status)

    safe_print(f"[USER] {text}")
    publish_ui_event("user", text)

    def respond(message: str) -> None:
        publish_ui_event("assistant", message)
        if on_reply is not None:
            try:
                on_reply(message)
            except Exception as error:
                log.info(
                    f"[REPLY CALLBACK] "
                    f"{type(error).__name__}: {error}"
                )
        if speak_output:
            speak(tts, message)

    # --------------------------------------------------------
    # 0. Явные команды звонка («позвони мне», «через N минут»)
    # Обрабатываются напрямую в любом режиме, включая code, где
    # у LLM нет инструментов звонка. Во время живого звонка блок
    # пропускаем: пользователь уже на линии, новый звонок завершил
    # бы текущий разговор.
    # --------------------------------------------------------

    if source != "call":
        try:
            handled_call, call_reply = call_service.handle_direct_call(
                text,
                address=address,
            )
        except Exception as error:
            handled_call, call_reply = False, ""
            log.info(
                f"[CALL] Ошибка прямой команды: "
                f"{type(error).__name__}: {error}"
            )
        if handled_call:
            log.info(f"[CALL] {call_reply}")
            finish_trace(call_reply, "call")
            respond(call_reply)
            return True

    # --------------------------------------------------------
    # 0b. Прямые команды шахматного агента
    # Обрабатываются до LLM, чтобы модель не «рассказывала» о
    # запуске агента вместо реального вызова инструмента.
    # --------------------------------------------------------

    chess_action = None
    try:
        from app import chess_bot

        chess_action = chess_bot.detect_command(text)
    except Exception as error:
        log.info(f"[CHESS] detect_command: {type(error).__name__}: {error}")
    if chess_action:
        try:
            chess_reply = chess_bot.handle_command(chess_action)
        except Exception as error:
            chess_reply = f"Шахматы: ошибка — {error}"
        log.info(f"[CHESS] {chess_action}: {chess_reply[:200]}")
        finish_trace(chess_reply, "chess")
        respond(chess_reply)
        return True

    # --------------------------------------------------------
    # 1. Простые локальные команды (не в режимах chat/code)
    # --------------------------------------------------------

    if mode != "chat":
        try:
            with commands.persona_context(persona_config):
                result = handle_command(text, memory=memory)

            if result == "__EXIT__":
                line = persona.exit_line(persona_config)
                finish_trace(line, "exit")
                respond(line)
                return False

            if result == "__USER_CANCELLED__":
                finish_trace("cancel", "cancelled")
                respond(f"Действие отменено, {address}.")
                return True

            if result:
                log.info(f"[COMMAND] {result}")
                finish_trace(result, "local")
                respond(persona.address_result(result, persona_config))
                return True

        except Exception as error:
            trace.event(
                "error",
                stage="local_command",
                error=f"{type(error).__name__}: {error}",
            )
            log.info(
                f"[COMMAND ERROR] "
                f"{type(error).__name__}: {error}"
            )

    # --------------------------------------------------------
    # 1b. Вопрос о кадре камеры — всегда смотрим свежий кадр.
    # Иначе модель в code-режиме не видит look_at_camera и повторяет
    # прошлое описание из истории.
    # --------------------------------------------------------

    if is_camera_question(text):
        camera_answer = ""
        try:
            camera_answer = str(
                pc_agent.look_at_camera(text) or ""
            ).strip()
        except Exception as error:
            log.info(
                f"[VISION ERROR] {type(error).__name__}: {error}"
            )
        if camera_answer and not camera_answer.startswith(
            "Не удалось проанализировать"
        ):
            log.info(f"[VISION] {camera_answer[:200]}")
            finish_trace(camera_answer, "vision")
            respond(
                persona.address_result(camera_answer, persona_config)
            )
            return True

    # --------------------------------------------------------
    # 2. Прямые команды управления компьютером (кроме беседы без инструментов)
    # --------------------------------------------------------

    if mode != "chat":
        try:
            result = pc_agent.handle(text)

            if result == "__EXIT__":
                line = persona.exit_line(persona_config)
                finish_trace(line, "exit")
                respond(line)
                return False

            if result == "__USER_CANCELLED__":
                finish_trace("cancel", "cancelled")
                respond(f"Действие отменено, {address}.")
                return True

            if result:
                log.info(f"[PC AGENT] {result}")
                finish_trace(result, "legacy")
                respond(persona.address_result(result, persona_config))
                return True

        except Exception as error:
            trace.event(
                "error",
                stage="legacy_command",
                error=f"{type(error).__name__}: {error}",
            )
            log.info(
                f"[PC AGENT ERROR] "
                f"{type(error).__name__}: {error}"
            )

    # --------------------------------------------------------
    # 3. Обработка через языковую модель
    # --------------------------------------------------------

    if not llm.use_llm:
        provider_env = {
            "opencode": "OPENCODE_API_KEY",
            "groq": "GROQ_API_KEY",
        }.get(getattr(llm, "provider", "deepseek"), "DEEPSEEK_API_KEY")
        message = (
            "Не удалось обработать команду. Языковая модель "
            f"отключена. Проверьте {provider_env} в .env."
        )
        finish_trace(message, "disabled")
        respond(message)
        return True

    set_status("thinking")

    pc_agent.current_trace = trace
    task_meta = {"source": source}
    try:
        # Во время звонка не создаём ещё один звонок по завершении
        # задачи: create_call завершил бы текущий разговор.
        if (
            source != "call"
            and call_service.current_call() is None
            and call_service.wants_call_on_finish(text)
        ):
            task_meta["call_on_finish"] = True
    except Exception:
        pass
    task_id = pc_agent.tasks.create(
        f"Запрос: {text}",
        kind="command",
        meta=task_meta,
    )
    pc_agent.tasks.start(task_id)
    answer = ""
    status = "ok"

    try:
        agent_config = (
            pc_agent.config.get("agent", {})
            if isinstance(pc_agent.config, dict)
            else {}
        )
        code_config = get_code_config(pc_agent.config)
        max_iterations = int(
            agent_config.get("max_iterations", 18)
        )
        resolution = resolve_project_reference(text, code_config)
        project_error = ""
        if resolution.status == "not_found":
            project_error = format_project_error(resolution)
            log.info(f"[CODE MODE] {project_error}")

        target_project = ""
        if resolution.status == "found" and resolution.path is not None:
            target_project = str(resolution.path)
        effective_project = target_project or str(
            code_config.get("project") or BASE_DIR
        ).strip()
        pc_agent.current_project = effective_project

        if mode == "code":
            max_iterations = max(
                max_iterations,
                int(code_config.get("max_iterations", 30)),
            )
            if not project_error:
                pc_agent.code_state.begin_task(
                    text,
                    effective_project,
                    session_id=str(getattr(llm, "session_id", "") or ""),
                )

        copilot_answer = None
        if (
            not project_error
            and mode == "code"
            and code_backend_uses_copilot(pc_agent.config)
        ):
            copilot_answer = run_copilot_backend(pc_agent, text, trace)
            if copilot_answer is not None:
                log.info(
                    "[CODE MODE] Ответ получен в GitHub Copilot."
                )
        elif mode == "code" and not project_error:
            log.info(
                "[CODE MODE] Работает LLM-агент "
                f"({getattr(llm, 'provider', 'deepseek')}/{llm.model})."
            )

        categories = None
        if (
            copilot_answer is None
            and not project_error
            and mode == "tasks"
            and agent_config.get("category_planning", True)
            and performance.category_planning_enabled()
            and needs_category_planning(text)
        ):
            categories = llm.plan_categories(
                text,
                pc_agent.registry.categories(),
            )
            if categories:
                log.info(f"[JARVIS] Категории инструментов: {categories}")
                trace.event(
                    "categories",
                    categories=", ".join(categories),
                )

        system = (
            persona.build_system_prompt(
                persona_config,
                persona.memory_summary(memory),
            )
            + persona.mode_system_appendix(mode)
        )
        if source == "call":
            # Звонок идёт через того же агента, что и чат: инструменты
            # доступны, но отвечать нужно коротко и без разметки —
            # ответ озвучивает телефон.
            system += "\n\n" + persona.call_voice_appendix(persona_config)

        rag_index = None
        try:
            rag_path = BASE_DIR / "data" / "rag.db"
            if rag_path.exists():
                from app.tools.ops import _rag

                candidate = _rag()
                if candidate.stats().get("chunks"):
                    rag_index = candidate
        except Exception:
            rag_index = None
        try:
            context_block = build_context(
                text,
                memory=memory,
                sessions=getattr(llm, "session_store", None),
                rag=rag_index,
            )
        except Exception as error:
            log.info(f"[CONTEXT] {type(error).__name__}: {error}")
            context_block = ""
        if context_block:
            system += "\n\n" + context_block

        if not project_error and copilot_answer is None and mode != "chat":
            if target_project:
                project_name = resolution.name or "проект"
                system += (
                    f"\nЦелевой проект: {target_project}. "
                    "Работай только с ним и передавай "
                    f'project="{project_name}" во все code_* '
                    "инструменты, если пользователь не назвал другой "
                    "проект.\n"
                )
            elif mode == "code":
                project = str(
                    code_config.get("project") or ""
                ).strip()
                if project:
                    system += (
                        f"\nПапка проекта по умолчанию: {project}. "
                        "Если пользователь не назвал другой проект — "
                        "работаешь с ним.\n"
                    )

        if project_error:
            answer = project_error
            status = "failed"
        elif copilot_answer is not None:
            answer = copilot_answer
        elif mode == "chat":
            last_emit = [0.0]

            def _on_delta(partial):
                now = time.monotonic()
                if now - last_emit[0] >= 0.15:
                    last_emit[0] = now
                    publish_ui_event("assistant_partial", partial)

            with _call_auto_confirm(pc_agent.safety, source == "call"):
                answer = llm.ask_stream(
                    text, system=system, on_delta=_on_delta
                )
        else:
            tool_kwargs = {}
            if mode == "code":
                tools = pc_agent.get_code_llm_tools(text)
                log.info(f"[CODE MODE] Инструментов: {len(tools)}")
                tool_kwargs = {
                    "max_tokens": int(
                        code_config.get("max_tokens", 8000)
                    ),
                    "parallel_tool_calls": bool(
                        code_config.get("parallel_tool_calls", True)
                    ),
                    "compact_max_chars": int(
                        code_config.get("compact_max_chars", 24000)
                    ),
                    "deadline_seconds": int(
                        code_config.get("timeout", 900)
                    ),
                }
            else:
                tools = pc_agent.get_llm_tools(
                    text,
                    categories=categories,
                )

            with _call_auto_confirm(pc_agent.safety, source == "call"):
                answer = llm.ask_with_tools(
                    prompt=text,
                    system=system,
                    tools=tools,
                    tool_executor=pc_agent.execute_tool,
                    max_iterations=max_iterations,
                    task_manager=pc_agent.tasks,
                    task_id=task_id,
                    trace=trace,
                    parallel_safe=pc_agent.is_tool_parallel_safe,
                    code_state=(
                        pc_agent.code_state if mode == "code" else None
                    ),
                    **tool_kwargs,
                )

        if answer:
            answer = str(answer).strip()

        if not answer:
            answer = "Не удалось получить ответ."
            reason = str(getattr(llm, "last_error", "")).strip()
            if reason:
                answer += f" Причина: {reason[:300]}"

        safe_print(f"[JARVIS] {answer}")

        respond(answer)

    except Exception as error:
        status = "error"
        log.info(
            f"[LLM ERROR] "
            f"{type(error).__name__}: {error}"
        )

        traceback.print_exc()
        trace.event(
            "error",
            error=f"{type(error).__name__}: {error}",
        )

        respond(
            f"Произошла ошибка при обработке запроса, {address}."
        )

    finally:
        pc_agent.current_trace = None
        task = pc_agent.tasks.get(task_id)
        if task is not None and task.get("status") in {
            "pending",
            "running",
        }:
            if status == "ok":
                pc_agent.tasks.complete(task_id, answer)
            else:
                pc_agent.tasks.fail(task_id, "Ошибка обработки запроса")
        if mode == "code":
            pc_agent.code_state.finish(
                "done" if status == "ok" and answer else "failed"
            )
        trace.finish(answer, status=status)

    return True


# ============================================================
# MAIN LOOP
# ============================================================

def run_assistant(
    listener: VoiceListener,
    tts: TTS,
    pc_agent: PCAgent,
    llm: LLMClient,
    memory: Memory | None = None,
    persona_config: dict | None = None,
    wake_config: dict | None = None,
) -> None:
    """
    Основной цикл голосового помощника.
    """

    global _TTS

    persona_config = persona_config or persona.normalize_config()
    wake_config = wake_config or {
        "enabled": False,
        "wake_words": ["джарвис"],
        "cooldown": 1.5,
        "ack": "",
        "follow_up_seconds": 8.0,
    }

    _TTS = tts
    call_service.subscribe_events(_on_call_service_event)
    try:
        set_call_microphone_muted(call_service.current_call() is not None)
    except Exception:
        set_call_microphone_muted(False)

    # Отдельный клиент для режима кода, если в config задана code.model,
    # отличная от llm.model. None — режим кода использует основной llm.
    code_llm = None

    def _sync_code_llm(new_config=None):
        nonlocal code_llm
        source_config = (
            new_config
            if isinstance(new_config, dict)
            else (config_module.read_config_file() or {})
        )
        base_cfg = get_llm_config(source_config)
        code_cfg = get_code_llm_config(source_config)
        if code_cfg["model"] == base_cfg["model"]:
            code_llm = None
            return None
        if code_llm is None:
            code_llm = llm.clone_for_model(code_cfg["model"])
        code_llm.reconfigure(
            api_key=code_cfg["api_key"],
            provider=code_cfg["provider"],
            model=code_cfg["model"],
            base_url=code_cfg["base_url"],
            fallback_base_url=code_cfg["fallback_base_url"],
            fallback_model=code_cfg["fallback_model"],
            fallback_api_key=code_cfg["fallback_api_key"],
            enabled=code_cfg["enabled"],
            request_timeout=code_cfg["request_timeout"],
        )
        return code_llm

    try:
        _sync_code_llm()
    except Exception as error:
        log.info(
            "[JARVIS] Не удалось настроить отдельную модель режима кода: "
            f"{type(error).__name__}: {error}"
        )
        code_llm = None
    if code_llm is not None:
        log.info(
            f"[JARVIS] LLM (code): {code_llm.provider} / {code_llm.model}"
        )

    def apply_character(new_config):
        persona_config.update(persona.normalize_config(new_config))
        character_tts = get_tts_config(new_config)
        tts.configure(
            voice=character_tts["voice"],
            voices=character_tts["voices"],
            pitch=character_tts["pitch"],
            rate=character_tts["rate"],
            gender=character_tts["gender"],
            fallback_voices=character_tts["fallback_voices"],
        )
        # Профиль пользователя может менять API-ключи и пожелания —
        # применяем их на лету, без перезапуска JARVIS.
        try:
            groq_config = get_groq_config(new_config)
            llm_config = get_llm_config(new_config)
            if hasattr(listener, "reconfigure"):
                listener.reconfigure(
                    api_key=groq_config["api_key"],
                    model=groq_config["stt_model"],
                )
            if hasattr(llm, "reconfigure"):
                llm.reconfigure(
                    api_key=llm_config["api_key"],
                    provider=llm_config["provider"],
                    model=llm_config["model"],
                    base_url=llm_config["base_url"],
                    fallback_base_url=llm_config["fallback_base_url"],
                    fallback_model=llm_config["fallback_model"],
                    fallback_api_key=llm_config["fallback_api_key"],
                    enabled=llm_config["enabled"],
                    request_timeout=llm_config["request_timeout"],
                )
            _sync_code_llm(new_config)
            if hasattr(pc_agent, "api_key"):
                pc_agent.api_key = groq_config["api_key"]
                pc_agent.vision_model = groq_config["vision_model"]
            if isinstance(new_config, dict):
                pc_agent.config = new_config
        except Exception as error:
            log.info(
                "[JARVIS] Не удалось применить профиль пользователя: "
                f"{type(error).__name__}: {error}"
            )

    characters.subscribe(apply_character)
    log.info("[JARVIS] Ассистент запущен.")

    startup = persona.startup_line(persona_config)
    speak(tts, startup)
    publish_ui_event("assistant", startup)
    publish_ui_event("command_catalog", get_command_catalog(pc_agent))

    try:
        from app import telegram_bot

        telegram_bot.start()
    except Exception as error:
        log.info(
            f"[TELEGRAM] Не удалось запустить управление: "
            f"{type(error).__name__}: {error}"
        )

    voice_commands: queue.Queue = queue.Queue()
    stop_listening = _STOP_EVENT
    pause_listening = threading.Event()
    last_wake_ack = 0.0
    follow_up_until = 0.0
    last_stt_notice_at = 0.0

    def idle_status() -> None:
        set_status("listening" if microphone_enabled() else "mic_off")

    def listen_for_voice_commands() -> None:
        nonlocal last_wake_ack, follow_up_until, last_stt_notice_at

        try:
            while not stop_listening.is_set():
                if pause_listening.wait(timeout=0.1):
                    continue
                if not microphone_enabled():
                    if stop_listening.wait(0.15):
                        break
                    continue
                try:
                    recognized_text = listener.listen_once()
                except Exception as error:
                    if stop_listening.is_set():
                        break
                    log.info(
                        f"[MIC ERROR] "
                        f"{type(error).__name__}: {error}"
                    )
                    publish_ui_event(
                        "error",
                        f"Ошибка микрофона: {error}",
                    )
                    time.sleep(1)
                    continue

                if pause_listening.is_set():
                    continue

                if not microphone_enabled():
                    continue

                if not recognized_text:
                    stt_error = str(
                        getattr(listener, "last_transcribe_error", "")
                        or ""
                    ).strip()
                    if stt_error:
                        now = time.monotonic()
                        if now - last_stt_notice_at >= 60.0:
                            last_stt_notice_at = now
                            log.info(f"[STT ERROR] {stt_error}")
                            publish_ui_event("error", stt_error)
                    continue

                log.info(f"[RECOGNIZED] {recognized_text}")
                text, has_wake_word = normalize_voice_text(
                    recognized_text,
                    wake_config["wake_words"],
                )

                if wake_config["enabled"] and not has_wake_word:
                    if time.monotonic() > follow_up_until:
                        log.info(
                            "[WAKE] Пропущено: нет обращения «Джарвис»."
                        )
                        continue

                if (
                    wake_config["enabled"]
                    and has_wake_word
                    and not text
                ):
                    now = time.monotonic()
                    if (
                        now - last_wake_ack
                        >= wake_config["cooldown"]
                    ):
                        last_wake_ack = now
                        follow_up_until = (
                            now
                            + wake_config["follow_up_seconds"]
                        )
                        voice_commands.put(("wake", ""))
                    continue

                if text:
                    if has_wake_word:
                        follow_up_until = (
                            time.monotonic()
                            + wake_config["follow_up_seconds"]
                        )
                    else:
                        follow_up_until = 0.0
                    log.info(f"[NORMALIZED] {text}")
                    if transcript_preview_enabled():
                        publish_ui_event("transcript_preview", text)
                        continue
                    voice_commands.put(("voice", text))
        except KeyboardInterrupt:
            log.info("[JARVIS] Получен сигнал остановки.")
            stop_listening.set()

    listener_thread = threading.Thread(
        target=listen_for_voice_commands,
        name="JARVIS-VoiceListener",
        daemon=True,
    )
    listener_thread.start()

    idle_status()

    try:
        while not stop_listening.is_set():
            mode = get_chat_mode()
            meta = {}
            try:
                item = _COMMAND_QUEUE.get_nowait()
                source = item[0]
                text = item[1]
                mode = item[2] if len(item) > 2 else mode
                on_reply = item[3] if len(item) > 3 else None
                if len(item) > 4 and isinstance(item[4], dict):
                    meta = item[4]
            except queue.Empty:
                try:
                    source, text = voice_commands.get(timeout=0.1)
                    on_reply = None
                except queue.Empty:
                    idle_status()
                    continue

            if source == "voice" and call_service.current_call() is not None:
                # Во время звонка разговор идёт через телефон; старые
                # голосовые команды, пойманные до отключения микрофона,
                # не должны запускать ответ ПК.
                continue

            cancel_event = meta.get("cancel_event")
            if cancel_event is not None and cancel_event.is_set():
                _abort_reply_callback(on_reply)
                continue
            if meta.get("cancelled"):
                _abort_reply_callback(on_reply)
                continue

            if source == "call":
                # Устаревшая реплика звонка не должна выполняться после
                # завершения разговора (в т.ч. с автоподтверждением
                # опасных инструментов).
                expected_call = str(meta.get("call_id") or "").strip()
                current_call = call_service.current_call()
                if current_call is None:
                    _abort_reply_callback(on_reply)
                    continue
                if (
                    expected_call
                    and str(current_call.get("id") or "") != expected_call
                ):
                    _abort_reply_callback(on_reply)
                    continue

            if source == "wake":
                pause_listening.set()
                try:
                    ack = (
                        wake_config["ack"]
                        or persona.wake_ack(persona_config)
                    )
                    publish_ui_event("assistant", ack)
                    speak(tts, ack)
                finally:
                    pause_listening.clear()
                    idle_status()
                continue

            if source == "announce":
                pause_listening.set()
                try:
                    publish_ui_event("assistant", text)
                    speak(tts, text)
                finally:
                    pause_listening.clear()
                    idle_status()
                continue

            pause_listening.set()
            # Новая команда снимает прошлую аварийную остановку: STOP
            # отменяет только выполнявшуюся на тот момент работу.
            if isinstance(cancel_event, threading.Event):
                _begin_command_cancel(cancel_event)
            else:
                _begin_command_cancel()
            try:
                if getattr(pc_agent.safety, "stop_event", None) is not None:
                    if pc_agent.safety.stop_event.is_set():
                        pc_agent.safety.resume()
            except Exception:
                pass
            reply_called = {"done": False}
            tracked_on_reply = None
            if callable(on_reply):

                def tracked_on_reply(
                    message,
                    _callback=on_reply,
                    _called=reply_called,
                ):
                    _called["done"] = True
                    return _callback(message)

                abort = getattr(on_reply, "abort", None)
                if callable(abort):
                    tracked_on_reply.abort = abort

            try:
                should_continue = process_command(
                    text=text,
                    tts=tts,
                    pc_agent=pc_agent,
                    llm=llm,
                    memory=memory,
                    persona_config=persona_config,
                    speak_output=(
                        source == "voice"
                        or (source != "call" and speak_text_enabled())
                    ),
                    source=source,
                    mode=mode,
                    on_reply=tracked_on_reply,
                    code_llm=code_llm,
                )
                if not should_continue:
                    stop_listening.set()
                    break
            except Exception as error:
                log.info(
                    f"[MAIN LOOP ERROR] "
                    f"{type(error).__name__}: {error}"
                )
                traceback.print_exc()
                publish_ui_event(
                    "error",
                    f"Ошибка выполнения команды: {error}",
                )
                if tracked_on_reply is not None and not reply_called["done"]:
                    try:
                        tracked_on_reply(
                            "Произошла ошибка при обработке команды."
                        )
                    except Exception:
                        pass
            finally:
                pause_listening.clear()
                idle_status()
    finally:
        stop_listening.set()
        call_service.unsubscribe_events(_on_call_service_event)
        try:
            set_call_microphone_muted(False)
        except Exception:
            pass
        _TTS = None
        try:
            get_scheduler().stop()
        except Exception:
            pass
        try:
            from app import telegram_bot

            telegram_bot.stop()
        except Exception:
            pass
        try:
            pc_agent.safety.stop()
        except Exception:
            pass
        try:
            pc_agent.tasks.cancel_all()
            pc_agent.tasks.flush()
            pc_agent.tasks.shutdown()
        except Exception:
            pass
        try:
            pc_agent.registry.close()
        except Exception:
            pass
        try:
            listener.close_meter()
        except Exception:
            pass
        global _ACTIVE_AGENT, _ACTIVE_LLM
        _ACTIVE_AGENT = None
        _ACTIVE_LLM = None
        shutdown_screen_assistant()


# ============================================================
# ENTRY POINT
# ============================================================

def main() -> None:
    """
    Точка входа. Может вызываться непосредственно
    из launcher.py в отдельном потоке.
    """

    # Мёртвый локальный прокси (VPN выключен) не должен превращать
    # каждый запрос Telegram/Groq в таймаут. Guard сам вернёт прокси,
    # когда он снова оживёт.
    try:
        from app import proxy

        proxy.start_guard()
    except Exception:
        pass

    try:
        (
            listener,
            tts,
            pc_agent,
            llm,
            memory,
            persona_config,
            wake_config,
        ) = initialize()

        run_assistant(
            listener=listener,
            tts=tts,
            pc_agent=pc_agent,
            llm=llm,
            memory=memory,
            persona_config=persona_config,
            wake_config=wake_config,
        )

    except Exception as error:
        set_status("error")

        log.info(
            f"[FATAL ERROR] "
            f"{type(error).__name__}: {error}"
        )

        traceback.print_exc()

    finally:
        try:
            from app import proxy

            proxy.stop_guard()
        except Exception:
            pass
        set_status("stopped")
        log.info("[JARVIS] Работа завершена.")


if __name__ == "__main__":
    main()