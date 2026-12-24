"""Регрессии по аудиту: таймауты, отмена, гонки и защита состояния."""

import collections
import itertools
import queue
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from app import call_service, remote_server
from app import logging as jarvis_logging
from app import main as jarvis_main
from app.llm_client import LLMClient
from app.screen_assistant import ScreenAssistant
from app.tasks import TaskManager
from app.tools.base import ToolContext, ToolRegistry, ToolSpec
from app.tools.coding import _iter_files

# ----------------------------------------------------------------------
# ToolRegistry
# ----------------------------------------------------------------------


class TestToolRegistryTimeouts:
    def test_queue_wait_does_not_eat_tool_timeout(self):
        registry = ToolRegistry(max_workers=1)
        started = threading.Event()
        try:
            @registry.tool("block", "block", timeout=5.0)
            def block():
                started.set()
                time.sleep(0.45)
                return "blocked"

            @registry.tool("quick", "quick", timeout=1.0)
            def quick():
                # Общее время (ожидание в очереди + выполнение) > timeout,
                # но само выполнение укладывается в timeout.
                time.sleep(0.7)
                return "ok"

            with registry:
                worker = threading.Thread(
                    target=registry.execute, args=("block", {})
                )
                worker.start()
                assert started.wait(1.0)
                result = registry.execute("quick", {})
                worker.join(timeout=2.0)
            assert result == "ok"
        finally:
            registry.close()

    def test_nested_call_does_not_deadlock_single_worker(self):
        registry = ToolRegistry(max_workers=1)
        try:
            @registry.tool("inner", "inner", timeout=1.0)
            def inner():
                return "inner-ok"

            @registry.tool("outer", "outer", timeout=2.0)
            def outer():
                return registry.execute("inner", {})

            with registry:
                assert registry.execute("outer", {}) == "inner-ok"
        finally:
            registry.close()

    def test_legacy_run_handler_has_timeout(self):
        registry = ToolRegistry(max_workers=1)
        try:
            spec = ToolSpec(
                name="legacy_slow",
                description="legacy",
                parameters={"type": "object"},
                handler=lambda: time.sleep(0.4) or "late",
                timeout=0.1,
            )
            result = registry.run_handler(spec, {})
            assert result.status == "timeout"
            assert "Таймаут" in result.to_text()
        finally:
            registry.close()


# ----------------------------------------------------------------------
# coding / обход файлов
# ----------------------------------------------------------------------


class TestCodingIterFiles:
    def test_ignores_unity_library_and_respects_limits(self, tmp_path):
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "main.py").write_text("print(1)", encoding="utf-8")
        library = tmp_path / "Library"
        library.mkdir()
        for index in range(30):
            (library / f"asset_{index}.py").write_text("x", encoding="utf-8")

        found = [
            path.relative_to(tmp_path).as_posix()
            for path in _iter_files(tmp_path, "*.py", limit=100)
        ]
        assert found == ["app/main.py"]

        # max_visited ограничивает обход даже при редком шаблоне.
        found_limited = list(
            _iter_files(tmp_path, "*.py", limit=100, max_visited=1)
        )
        assert len(found_limited) <= 1


# ----------------------------------------------------------------------
# main: STOP/отмена/события
# ----------------------------------------------------------------------


class TestStopAndEvents:
    def test_emergency_stop_does_not_kill_future_commands(self):
        with (
            patch.object(jarvis_main, "_COMMAND_QUEUE", queue.Queue()),
            patch.object(jarvis_main, "_STOP_EVENT", threading.Event()),
            patch.object(jarvis_main, "_ACTIVE_AGENT", None),
            patch.object(jarvis_main, "_LISTENER", None),
            patch("app.notifier.notify"),
        ):
            jarvis_main._begin_command_cancel()
            jarvis_main.cancel_current_command()
            assert jarvis_main._CANCEL_SIGNAL.is_set()

            jarvis_main.stop_assistant(emergency=True)
            assert not jarvis_main._STOP_EVENT.is_set()

            token = jarvis_main._begin_command_cancel()
            assert not token.is_set()
            assert not jarvis_main._CANCEL_SIGNAL.is_set()

    def test_stop_drains_queue_and_aborts_callbacks(self):
        command_queue = queue.Queue()
        aborted = []

        def callback(_text):
            return None

        callback.abort = lambda: aborted.append("abort")
        callback.call_id = "call-1"

        with (
            patch.object(jarvis_main, "_COMMAND_QUEUE", command_queue),
            patch.object(jarvis_main, "_STOP_EVENT", threading.Event()),
            patch.object(jarvis_main, "_ACTIVE_AGENT", None),
            patch.object(jarvis_main, "_LISTENER", None),
            patch("app.notifier.notify"),
        ):
            jarvis_main.submit_chat_message(
                "реплика", source="call", on_reply=callback
            )
            jarvis_main.stop_assistant(emergency=True)

        assert command_queue.empty()
        assert aborted == ["abort"]

    def test_drain_batches_and_marks_gap(self, monkeypatch):
        events = collections.deque(maxlen=5)
        monkeypatch.setattr(jarvis_main, "_UI_EVENTS", events)
        monkeypatch.setattr(jarvis_main, "_UI_EVENT_SEQ", itertools.count(1))
        monkeypatch.setattr(jarvis_main, "_UI_EVENTS_WATERMARK", 0)
        monkeypatch.setattr(jarvis_main, "_UI_EVENTS_LOCK", threading.Lock())

        for index in range(8):
            jarvis_main.publish_ui_event("system", f"e{index + 1}")

        batch = jarvis_main.drain_ui_events(1, limit=3)
        assert [seq for seq, _, _ in batch] == [3, 4, 5]
        assert batch[0][1] == "events_gap"
        assert batch[0][2]["skipped"] == 2
        assert [payload for _, _, payload in batch[1:]] == ["e4", "e5"]

        rest = jarvis_main.drain_ui_events(5, limit=10)
        assert [seq for seq, _, _ in rest] == [6, 7, 8]


# ----------------------------------------------------------------------
# CallService
# ----------------------------------------------------------------------


BASE_CALLS = {
    "calls": {
        "enabled": True,
        "audio": False,
        "ring_timeout_seconds": 30,
        "call_ttl_seconds": 10,
    }
}


@pytest.fixture()
def calls_config():
    state = {"config": {"calls": dict(BASE_CALLS["calls"])}}

    def read():
        return state["config"]

    with (
        patch.object(
            call_service.config_module,
            "read_config_file",
            side_effect=read,
        ),
        patch.object(
            call_service.config_module,
            "save_config",
            side_effect=lambda value: state.update(config=value),
        ),
    ):
        call_service.reset_call_service()
        yield state
        call_service.reset_call_service()


class TestCallServiceFixes:
    def test_answered_call_has_ttl_watchdog(self, calls_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        assert call["state"] == "ringing"
        service.answer_call(call["id"], by="android")
        timer = service._timers.get(call["id"])
        assert timer is not None
        assert timer.name.startswith("JARVIS-CallTtl-")

        listener_seen = []

        def listener(event_type, payload, active):
            listener_seen.append((event_type, payload["state"], active))

        call_service.subscribe_events(listener)
        try:
            service._ttl_timeout(call["id"])
        finally:
            call_service.unsubscribe_events(listener)
        ended = service.current_call(include_terminal=True)
        assert ended["state"] == "ended"
        assert ("call_ended", "ended", False) in listener_seen

    def test_replaced_call_events_capture_active_flag(self, calls_config):
        service = call_service.get_call_service()
        seen = []

        def listener(event_type, payload, active):
            seen.append((event_type, payload["id"], active))

        call_service.subscribe_events(listener)
        try:
            first = service.create_call("Первый", "Раз", force=True)
            second = service.create_call("Второй", "Два", force=True)
        finally:
            call_service.unsubscribe_events(listener)
        assert ("call_ended", first["id"], False) in seen
        assert ("call_incoming", second["id"], True) in seen

    def test_reset_wakes_long_poll_with_old_revision(self, calls_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        rev = service.state_payload()["revision"]
        assert rev > 0
        # Клиент со старой ревизией после рестарта сервера не ждёт таймаут.
        started = time.monotonic()
        stale = service.wait_for_change(rev + 100, timeout=1.0)
        assert time.monotonic() - started < 0.3
        assert stale["revision"] == rev

        result = {}

        def waiter():
            result["state"] = service.wait_for_change(rev, timeout=5.0)

        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.05)
        service.reset()
        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert result["state"]["revision"] == 0
        assert call is not None

    def test_voice_turn_releases_session_lock_for_agent(self, calls_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        service.answer_call(call["id"], by="android")
        lock_free = {}

        def fake_agent(text, timeout=None, call_id=""):
            session = self._session
            lock_free["acquired"] = session.lock.acquire(blocking=False)
            if lock_free["acquired"]:
                session.lock.release()
            return "Ответ агента."

        service = call_service.get_call_service()
        original_get = service._voice_session_for

        def capture_session(call_id=None):
            public, session = original_get(call_id)
            self._session = session
            return public, session

        with (
            patch.object(service, "_ask_pc_agent", side_effect=fake_agent),
            patch.object(service, "_voice_session_for", side_effect=capture_session),
        ):
            result = service.process_voice_turn(call["id"], "привет")
        assert lock_free.get("acquired") is True
        assert result["reply"] == "Ответ агента."
        assert call["id"] in service._timers

    def test_call_end_aborts_pending_agent_reply(self, calls_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        service.answer_call(call["id"], by="android")
        submitted = threading.Event()

        def fake_submit(text, mode=None, on_reply=None, source="chat"):
            submitted.set()
            return True

        outcome = {}

        def run_turn():
            try:
                outcome["result"] = service.process_voice_turn(
                    call["id"], "долгая задача"
                )
            except Exception as error:
                outcome["error"] = error

        with (
            patch("app.main.assistant_running", return_value=True),
            patch("app.main.submit_chat_message", side_effect=fake_submit),
            patch.object(call_service, "VOICE_AGENT_TIMEOUT", 10.0),
        ):
            thread = threading.Thread(target=run_turn)
            thread.start()
            assert submitted.wait(1.0)
            deadline = time.monotonic() + 1.0
            while (
                not service._pending_replies.get(call["id"])
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            ended = time.monotonic()
            service.end_call(call["id"], by="android")
            thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert time.monotonic() - ended < 1.5
        assert isinstance(outcome.get("error"), call_service.CallInactiveError)


# ----------------------------------------------------------------------
# LLMClient
# ----------------------------------------------------------------------


class TestLLMClientFixes:
    def test_stream_closes_response(self):
        closed = []

        class Response:
            status_code = 200
            encoding = "ISO-8859-1"
            text = ""

            def iter_lines(self, decode_unicode=False):
                yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
                yield "data: [DONE]"

            def close(self):
                closed.append(True)

        class Session:
            def post(self, *args, **kwargs):
                return Response()

        client = LLMClient(api_key="test-key", use_llm=True)
        with patch("app.llm_client._http_session", return_value=Session()):
            answer = client._ask_stream_once(
                "привет", None, None, client.api_url, client.api_key
            )
        assert answer == "ok"
        assert closed == [True]

    def test_oversized_payload_does_not_mutate_history(self):
        client = LLMClient(api_key="test-key", use_llm=True)
        long_text = "x" * 5000
        client.history = [{"role": "user", "content": long_text}]
        messages = client._messages("", "новый вопрос")
        payload = {"messages": messages, "max_tokens": 3000}
        client._reduce_oversized_payload(payload, 0)
        assert client.history[0]["content"] == long_text

    def test_circuit_breaker_opens_on_client_error(self):
        client = LLMClient(
            api_key="test-key",
            use_llm=True,
            max_retries=0,
        )

        def fail(*args, **kwargs):
            client.last_error = "HTTP 401: неверный ключ."
            return None, False

        with patch.object(client, "_request_with_size_retries", side_effect=fail):
            for _ in range(client.CIRCUIT_THRESHOLD):
                assert client._request({"messages": []}) is None
        assert client._circuit_open("primary")

    def test_ask_with_tools_deadline_stops_agent(self):
        client = LLMClient(api_key="test-key", use_llm=True)
        calls = []

        def fake_request(payload):
            calls.append(payload)
            time.sleep(0.15)
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "1",
                        "type": "function",
                        "function": {"name": "x", "arguments": "{}"},
                    }
                ],
            }

        with patch.object(client, "_request", side_effect=fake_request):
            answer = client.ask_with_tools(
                "задача",
                "",
                [{"type": "function", "function": {"name": "x"}}],
                lambda name, args: "ok",
                max_iterations=5,
                deadline_seconds=0.05,
            )
        assert "лимит времени" in answer
        assert len(calls) == 1

    def test_ask_messages_surfaces_error(self):
        client = LLMClient(api_key="test-key", use_llm=True)
        with patch.object(client, "_request", return_value=None):
            assert client.ask_messages([{"role": "user", "content": "x"}]) == ""
        assert client.last_error


# ----------------------------------------------------------------------
# STT / doctor / логи / proxy
# ----------------------------------------------------------------------


class TestListenerAndLogging:
    def test_groq_client_timeout_and_error_classification(self):
        from app.listener import VoiceListener

        captured = {}

        class FakeGroq:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        client = VoiceListener._make_groq_client(FakeGroq, "key")
        assert isinstance(client, FakeGroq)
        assert captured["timeout"] == 20.0
        assert captured["max_retries"] == 0

        listener = VoiceListener(api_key="", local_model="")
        listener.last_error = ""
        listener.last_error_code = ""
        listener._classify_groq_error(
            type("Error", (Exception,), {"status_code": 403})("Forbidden")
        )
        assert listener.last_error_code == "auth"
        assert "GROQ_API_KEY" in listener.last_error

        listener._classify_groq_error(
            type("Error", (Exception,), {"status_code": 429})("rate")
        )
        assert listener.last_error_code == "rate_limit"

    def test_log_filter_redacts_telegram_bot_token(self):
        record = jarvis_logging.logging.LogRecord(
            "app.telegram_bot",
            30,
            __file__,
            1,
            "[TELEGRAM] https://api.telegram.org/bot9082087739:"
            "AAErtYhiIqcxsgs5BAhcgotluqZ7DFPjDw8/getUpdates",
            (),
            None,
        )
        jarvis_logging._REDACT_FILTER.filter(record)
        message = record.getMessage()
        assert "AAErtYhi" not in message
        assert "bot***" in message


# ----------------------------------------------------------------------
# TaskManager
# ----------------------------------------------------------------------


class TestTaskManagerFixes:
    def test_terminal_status_is_protected(self, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", save_delay=0)
        try:
            task_id = tasks.create("Задача", meta={"call_on_finish": True})
            tasks.start(task_id)
            tasks.cancel(task_id)
            task = tasks.complete(task_id, "воркер всё же завершился")
            assert task["status"] == "cancelled"
            assert task["result"] == ""
            assert tasks.get(task_id)["status"] == "cancelled"
        finally:
            tasks.shutdown()

    def test_task_context_reaches_tool_worker(self, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", save_delay=0)
        registry = ToolRegistry(context=ToolContext(tasks=tasks))
        try:
            @registry.tool("who", "who")
            def who():
                return tasks.current_task_id() or "none"

            task_id = tasks.create("Контекст")
            with tasks.using_task(task_id):
                assert registry.execute("who", {}) == task_id
            assert registry.execute("who", {}) == "none"
        finally:
            registry.close()
            tasks.shutdown()

    def test_background_future_is_cleaned_up(self, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", save_delay=0)
        done = threading.Event()
        try:
            task_id = tasks.run_background("Быстрая", lambda: done.set() or "ok")
            assert done.wait(1.0)
            deadline = time.monotonic() + 2.0
            while task_id in tasks._futures and time.monotonic() < deadline:
                time.sleep(0.01)
            assert task_id not in tasks._futures
        finally:
            tasks.shutdown()
        with pytest.raises(RuntimeError):
            tasks.run_background("После shutdown", lambda: "x")


# ----------------------------------------------------------------------
# ScreenAssistant / remote / UI static
# ----------------------------------------------------------------------


class TestScreenAssistantStop:
    def test_stop_cancels_queued_jobs_and_clears_queue(self):
        assistant = ScreenAssistant()
        assistant._publish = lambda *args, **kwargs: None
        assistant._run_action = lambda job: {
            "text": "ok",
            "meta": {},
            "engine": "test",
        }
        try:
            assistant.submit("chat", {"text": "раз"})
            assistant.stop()
            deadline = time.monotonic() + 2.0
            while assistant.is_busy() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not assistant.is_busy()
            assert assistant._queue.qsize() <= 1
        finally:
            assistant.stop()


class TestRemoteAndUiHardening:
    def test_oversized_body_closes_connection(self):
        import socket

        class Bridge:
            def handle(self, method, payload, consumer="remote"):
                return {}

        with patch.object(
            remote_server, "get_remote_token", return_value="tok"
        ), patch.object(
            remote_server,
            "_remote_policy",
            return_value={"poll"},
        ):
            server = remote_server.RemoteServer(Bridge(), port=0)
            server.start()
            try:
                sock = socket.create_connection(
                    (server.host, server.port), timeout=3
                )
                try:
                    sock.sendall(
                        (
                            "POST /rpc HTTP/1.1\r\n"
                            f"Host: {server.host}:{server.port}\r\n"
                            "Authorization: Bearer tok\r\n"
                            "Content-Type: application/json\r\n"
                            f"Content-Length: {remote_server.MAX_BODY + 100}\r\n"
                            "\r\n"
                        ).encode("ascii")
                    )
                    data = b""
                    while True:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                        if b"400" in data and b"\r\n\r\n" in data:
                            break
                    assert b"400" in data
                finally:
                    sock.close()
            finally:
                server.stop()

    def test_index_has_no_inline_probe_and_sw_skips_streams(self):
        root = Path(__file__).resolve().parents[1]
        index = (root / "ui" / "index.html").read_text(encoding="utf-8")
        sw = (root / "ui" / "sw.js").read_text(encoding="utf-8")
        assert "inline-probe" not in index
        assert "X-Jarvis-Login" not in index
        assert "/call/tts/" in sw
        assert "/call/events" in sw
        assert "/camera/landmarks" in sw
        assert "X-Jarvis-Login" in sw
