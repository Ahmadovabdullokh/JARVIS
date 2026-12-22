"""Тесты звонков-уведомлений: сервис, задачи, remote API и UI-мост."""

import json
import sys
import threading
import time
import types
from http.client import HTTPConnection
from unittest.mock import patch

import pytest

from app import call_service, remote_server
from app.tasks import TaskManager
from app.ui_bridge import UiBridge


class _FakeBridge:
    def handle(self, method, payload, consumer="remote"):
        return {}


BASE_CONFIG = {
    "calls": {
        "enabled": True,
        "audio": False,
        "ring_timeout_seconds": 30,
    }
}


@pytest.fixture(autouse=True)
def fresh_calls():
    call_service.reset_call_service()
    yield
    call_service.reset_call_service()


def _config_with(**calls):
    merged = dict(BASE_CONFIG["calls"])
    merged.update(calls)
    return {"calls": merged}


def _calls_cfg(**calls):
    return call_service.calls_config(_config_with(**calls))


@pytest.fixture()
def patched_config():
    state = {"config": _config_with()}

    def read():
        return state["config"]

    def save(value):
        state["config"] = value

    with (
        patch.object(
            call_service.config_module,
            "read_config_file",
            side_effect=read,
        ),
        patch.object(
            call_service.config_module,
            "save_config",
            side_effect=save,
        ),
    ):
        yield state


class TestCallPhraseDetection:
    def test_positive_phrases(self):
        assert call_service.wants_call_on_finish(
            "сделай отчёт и позвони мне, когда закончишь"
        )
        assert call_service.wants_call_on_finish(
            "позвони, как только задача будет готова"
        )
        assert call_service.wants_call_on_finish(
            "когда закончишь, позвони мне"
        )
        assert call_service.wants_call_on_finish(
            "после того как всё сделаешь, набери меня"
        )

    def test_negative_phrases(self):
        assert not call_service.wants_call_on_finish("открой браузер")
        assert not call_service.wants_call_on_finish(
            "не звони мне, когда закончишь"
        )
        assert not call_service.wants_call_on_finish(
            "позвони маме вечером"
        )

    def test_immediate_call_parser(self):
        assert call_service.parse_immediate_call("Позвони мне") == {"message": ""}
        assert call_service.parse_immediate_call("позвони") == {"message": ""}
        assert call_service.parse_immediate_call(
            "Джарвис, позвони мне, пожалуйста!"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "перезвони мне сейчас"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "сделай звонок"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "позвони мне и скажи что пора заканчивать"
        ) == {"message": "пора заканчивать"}
        assert call_service.parse_immediate_call(
            "позвони мне, хочу проверить связь"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "Звони мне и расскажи шутку"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "звони и расскажи шутку"
        ) == {"message": ""}
        assert call_service.parse_immediate_call(
            "позвони мне, когда закончишь"
        ) is None
        assert call_service.parse_immediate_call(
            "позвони мне через 10 минут"
        ) is None
        assert call_service.parse_immediate_call("позвони маме") is None
        assert call_service.parse_immediate_call(
            "не звони мне"
        ) is None

    def test_delayed_call_parser(self):
        parsed = call_service.parse_delayed_call("позвони мне через 10 минут")
        assert parsed["delay_seconds"] == 600
        assert parsed["message"] == ""
        parsed = call_service.parse_delayed_call(
            "напомни через 30 секунд что пора заканчивать"
        )
        assert parsed["delay_seconds"] == 30
        assert parsed["message"] == "пора заканчивать"
        parsed = call_service.parse_delayed_call(
            "через 2 часа позвони мне"
        )
        assert parsed["delay_seconds"] == 7200
        assert call_service.parse_delayed_call(
            "звони мне через 5 минут"
        )["delay_seconds"] == 300
        assert call_service.parse_delayed_call("позвони мне") is None
        assert call_service.parse_delayed_call(
            "позвони мне когда закончишь"
        ) is None

    def test_handle_direct_call_immediate(self, patched_config):
        handled, reply = call_service.handle_direct_call(
            "Позвони мне", address="сэмпай"
        )
        assert handled is True
        assert "Звоню" in reply
        call = call_service.get_call_service().snapshot()
        assert call is not None
        assert call["reason"] == "manual"

    def test_handle_direct_call_message_and_delayed(self, patched_config):
        handled, reply = call_service.handle_direct_call(
            "позвони мне и скажи пора заканчивать", address="сэр"
        )
        assert handled is True
        call = call_service.get_call_service().snapshot()
        assert call["text"] == "пора заканчивать"

        with patch(
            "app.call_service.schedule_call",
            return_value={"scheduled": True, "delay_seconds": 600.0, "text": "x"},
        ) as scheduled:
            handled, reply = call_service.handle_direct_call(
                "позвони мне через 10 минут", address="сэр"
            )
        assert handled is True
        assert "10 минут" in reply
        scheduled.assert_called_once_with(600.0, "")

    def test_handle_direct_call_ignores_other_phrases(self, patched_config):
        assert call_service.handle_direct_call("открой браузер") == (False, "")
        assert call_service.handle_direct_call(
            "позвони мне, когда закончишь"
        ) == (False, "")

    def test_handle_direct_call_disabled(self, patched_config):
        patched_config["config"] = _config_with(enabled=False)
        handled, reply = call_service.handle_direct_call("позвони мне")
        assert handled is True
        assert "отключены" in reply
        assert call_service.get_call_service().snapshot() is None


class TestBuildCallText:
    def test_done_with_result(self):
        task = {"title": "Запрос: проверь тесты", "meta": {}}
        text = call_service.build_call_text(
            task,
            "done",
            "Все 536 тестов прошли успешно.",
            _calls_cfg(),
        )
        assert "проверь тесты" in text
        assert "завершена" in text
        assert "536" in text

    def test_failed_with_error(self):
        task = {"title": "Сборка", "meta": {}}
        text = call_service.build_call_text(
            task,
            "failed",
            "Ошибка сборки",
            _calls_cfg(),
        )
        assert "с ошибкой" in text
        assert "Ошибка сборки" in text

    def test_custom_message_wins(self):
        task = {
            "title": "Задача",
            "meta": {"call_message": "Пора заканчивать работу."},
        }
        text = call_service.build_call_text(
            task,
            "done",
            "результат",
            _calls_cfg(),
        )
        assert text == "Пора заканчивать работу."

    def test_result_can_be_disabled_and_truncated(self):
        task = {"title": "Задача", "meta": {}}
        cfg = _calls_cfg(include_result=False)
        text = call_service.build_call_text(task, "done", "x" * 500, cfg)
        assert "Результат" not in text

        cfg = _calls_cfg(result_chars=20)
        text = call_service.build_call_text(task, "done", "y" * 500, cfg)
        assert len(text) < 140

    def test_cleans_markdown_and_links(self):
        task = {"title": "Задача", "meta": {}}
        text = call_service.build_call_text(
            task,
            "done",
            "**Готово** [ссылка](https://example.com) `код`",
            _calls_cfg(),
        )
        assert "*" not in text
        assert "https://" not in text


class TestCallService:
    def test_create_call_and_state(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", reason="manual")
        assert call["state"] == "ringing"
        assert call["text"] == "Привет"
        assert call["character"]["id"] in {"jarvis", "sakura", "kira"}
        assert call["audio_ready"] is False

        state = service.state_payload()
        assert state["call"]["id"] == call["id"]
        assert service.snapshot()["id"] == call["id"]

    def test_disabled_skips_auto_call_but_force_works(self, patched_config):
        patched_config["config"] = _config_with(enabled=False)
        service = call_service.get_call_service()
        assert service.create_call("Тест", "Текст") is None
        forced = service.create_call("Тест", "Текст", force=True)
        assert forced is not None
        assert forced["id"]

    def test_answer_by_android_then_end(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет")
        answered = service.answer_call(call["id"], by="android")
        assert answered["state"] == "answered"
        assert answered["answered_by"] == "android"
        ended = service.end_call(call["id"], by="android")
        assert ended["state"] == "ended"
        assert service.snapshot() is None

    def test_answer_by_desktop_speaks_and_ends(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет")
        spoken = []
        with patch(
            "app.main.speak_text_now",
            side_effect=lambda text: spoken.append(text) or True,
        ):
            answered = service.answer_call(call["id"], by="desktop")
            assert answered["state"] == "answered"
            deadline = time.time() + 2
            while service.current_call(include_terminal=True)["state"] != "ended":
                assert time.time() < deadline
                time.sleep(0.01)
        assert spoken == ["Привет"]
        assert service.current_call(include_terminal=True)["state"] == "ended"

    def test_decline_and_missed(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет")
        declined = service.decline_call(call["id"], by="android")
        assert declined["state"] == "declined"

        call2 = service.create_call("Тест 2", "Привет 2")
        service._ring_timeout(call2["id"])
        assert service.current_call(include_terminal=True)["state"] == "missed"

    def test_ack_call_actions(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет")
        assert service.ack_call(call["id"], "answered")["answered_by"] == "android"
        assert service.ack_call(call["id"], "ended")["state"] == "ended"
        with pytest.raises(ValueError):
            service.ack_call(call["id"], "unknown")

    def test_event_listeners_receive_active_state(self, patched_config):
        service = call_service.get_call_service()
        seen = []

        def listener(event_type, call, active):
            seen.append((event_type, call["state"], active))

        call_service.subscribe_events(listener)
        try:
            call = service.create_call("Тест", "Привет")
            assert ("call_incoming", "ringing", True) in seen
            service.answer_call(call["id"], by="android")
            assert ("call_answered", "answered", True) in seen
            service.end_call(call["id"])
            assert ("call_ended", "ended", False) in seen

            seen.clear()
            service.create_call("Ещё", "Текст")
            call_service.reset_call_service()
            assert ("call_ended", "ringing", False) in seen
        finally:
            call_service.unsubscribe_events(listener)

    def test_new_call_replaces_active(self, patched_config):
        service = call_service.get_call_service()
        first = service.create_call("Первый", "Раз")
        second = service.create_call("Второй", "Два")
        assert second["id"] != first["id"]
        assert service.current_call()["id"] == second["id"]
        history = {item["id"]: item for item in service.history()}
        assert history[first["id"]]["state"] == "ended"

    def test_wait_for_change_immediate_and_wakes(self, patched_config):
        service = call_service.get_call_service()
        initial = service.wait_for_change(-1, timeout=0.2)
        assert initial["revision"] >= 0
        assert initial["call"] is None
        rev = initial["revision"]

        result = {}

        def waiter():
            result["state"] = service.wait_for_change(rev, timeout=2.0)

        thread = threading.Thread(target=waiter)
        thread.start()
        time.sleep(0.05)
        created = service.create_call("Пробуждение", "Текст")
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert result["state"]["revision"] > rev
        assert result["state"]["call"]["id"] == created["id"]

    def test_timeout_returns_same_revision(self, patched_config):
        service = call_service.get_call_service()
        state = service.state_payload()
        waited = service.wait_for_change(state["revision"], timeout=0.05)
        assert waited["revision"] == state["revision"]

    def test_audio_path_validation(self, patched_config, tmp_path):
        service = call_service.get_call_service()
        service.calls_dir = tmp_path
        (tmp_path / "abcdef123456.mp3").write_bytes(b"ID3fake")
        assert service.audio_path("abcdef123456") == tmp_path / "abcdef123456.mp3"
        assert service.audio_path("../secret") is None
        assert service.audio_path("missing") is None

    def test_outgoing_call_is_answered_to_pc(self, patched_config):
        patched_config["config"] = {
            "calls": dict(BASE_CONFIG["calls"]),
            "persona": {
                "character": "sakura",
                "name": "Сакура",
                "address": "сэмпай",
            },
        }
        service = call_service.get_call_service()
        call = service.start_outgoing_call(by="android")
        assert call is not None
        assert call["state"] == "answered"
        assert call["direction"] == "to_pc"
        assert call["answered_by"] == "android"
        assert call["desktop"] is False
        assert call["android"] is True
        assert call["character"]["name"] == "Сакура"
        assert "сэмпай" in call["text"]
        assert "JARVIS" not in call["text"]
        ended = service.end_call(call["id"], by="android")
        assert ended["state"] == "ended"

    def test_voice_turn_uses_persona_and_history(self, patched_config):
        patched_config["config"] = {
            "calls": dict(BASE_CONFIG["calls"]),
            "persona": {
                "character": "sakura",
                "name": "Сакура",
                "address": "сэмпай",
            },
        }
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет, сэмпай!", force=True)
        service.answer_call(call["id"], by="android")
        captured = []

        class FakeLLM:
            use_llm = True

            def ask_messages(self, messages, system=None, max_tokens=None,
                             temperature=0.6):
                captured.append({"messages": list(messages), "system": system})
                if len(captured) == 1:
                    return "Давай обсудим план, сэмпай!"
                return "Второй ответ."

        with patch("app.main.get_llm", return_value=FakeLLM()):
            first = service.process_voice_turn(
                call["id"], "Обсудим план действий?"
            )
            second = service.process_voice_turn(
                call["id"], "А что дальше?"
            )

        assert first["ok"] is True
        assert first["transcript"] == "Обсудим план действий?"
        assert "план" in first["reply"]
        assert first["audio_ready"] is False
        assert second["transcript"] == "А что дальше?"
        system = captured[0]["system"]
        assert "аниме-помощница" in system
        assert "Сакура" in system
        assert "ТЕЛЕФОННОГО ЗВОНКА" in system
        assert "дворецкий" not in system
        assert captured[0]["messages"][-1]["content"] == (
            "Обсудим план действий?"
        )
        assert any(
            item["role"] == "assistant"
            and item["content"] == "Привет, сэмпай!"
            for item in captured[0]["messages"]
        )
        assert any(
            item["content"] == "Обсудим план действий?"
            for item in captured[1]["messages"]
        )

    def test_voice_turn_rejects_inactive_call(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        with pytest.raises(call_service.CallInactiveError):
            service.process_voice_turn(call["id"], "Привет")
        service.answer_call(call["id"], by="android")
        service.end_call(call["id"], by="android")
        with pytest.raises(call_service.CallInactiveError):
            service.process_voice_turn(call["id"], "Привет")

    def test_voice_turn_returns_tts_stream_url(self, patched_config):
        patched_config["config"] = {
            "calls": _config_with(audio=True)["calls"],
        }
        service = call_service.get_call_service()
        with patch.object(service, "_generate_audio_thread"):
            call = service.create_call("Тест", "Привет", force=True)
        service.answer_call(call["id"], by="android")
        fake = type(
            "Fake",
            (),
            {"use_llm": True,
             "ask_messages": lambda self, *a, **k: "Короткий ответ."},
        )()
        with patch("app.main.get_llm", return_value=fake):
            result = service.process_voice_turn(call["id"], "Скажи привет")
        assert result["reply"] == "Короткий ответ."
        assert result["stream_url"].startswith("/call/tts/")
        turn_id = result["stream_url"].rsplit("/", 1)[-1][:-4]
        text, _raw = service.get_tts_entry(turn_id)
        assert text == "Короткий ответ."
        assert service.get_tts_entry("../bad") is None

    def test_voice_turn_fallback_without_llm(self, patched_config):
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        service.answer_call(call["id"], by="android")
        fake = type("Fake", (), {"use_llm": False})()
        with patch("app.main.get_llm", return_value=fake):
            result = service.process_voice_turn(call["id"], "Ты меня слышишь?")
        assert result["ok"] is True
        assert result["transcript"] == "Ты меня слышишь?"
        assert result["reply"]

    def test_call_me_defaults_use_character_name(self, patched_config):
        patched_config["config"] = {
            "calls": dict(BASE_CONFIG["calls"]),
            "persona": {
                "character": "kira",
                "name": "Кира",
                "address": "командир",
            },
        }
        service = call_service.get_call_service()
        call = service.call_me("")
        assert call is not None
        assert call["character"]["name"] == "Кира"
        assert "JARVIS" not in call["title"]
        assert "JARVIS" not in call["text"]
        assert "Кира" in call["text"]


class TestVoiceTurnUsesPcAgent:
    def _answered_call(self, service):
        call = service.create_call("Тест", "Привет", force=True)
        service.answer_call(call["id"], by="android")
        return call

    def test_voice_turn_goes_through_pc_chat(self, patched_config):
        service = call_service.get_call_service()
        call = self._answered_call(service)
        captured = {}

        def fake_submit(text, mode=None, on_reply=None, source="chat"):
            captured.update(
                text=text,
                mode=mode,
                source=source,
                has_reply=on_reply is not None,
            )
            on_reply("Посмотрел проект PythonProject10, сэр.")
            return True

        with patch("app.main.assistant_running", return_value=True), patch(
            "app.main.submit_chat_message", side_effect=fake_submit
        ):
            result = service.process_voice_turn(
                call["id"], "посмотри python project 10"
            )

        assert result["ok"] is True
        assert result["reply"] == "Посмотрел проект PythonProject10, сэр."
        assert result["transcript"] == "посмотри python project 10"
        assert captured == {
            "text": "посмотри python project 10",
            "mode": None,
            "source": "call",
            "has_reply": True,
        }

    def test_voice_turn_timeout_reports_chat_progress(self, patched_config):
        service = call_service.get_call_service()
        call = self._answered_call(service)

        with patch("app.main.assistant_running", return_value=True), patch(
            "app.main.submit_chat_message", return_value=True
        ), patch.object(call_service, "VOICE_AGENT_TIMEOUT", 0.05):
            result = service.process_voice_turn(call["id"], "сделай отчёт")

        assert result["ok"] is True
        assert "чат" in result["reply"].lower()

    def test_voice_turn_falls_back_when_assistant_not_running(
        self, patched_config
    ):
        service = call_service.get_call_service()
        call = self._answered_call(service)

        class FakeLLM:
            use_llm = True

            def ask_messages(self, messages, system=None, max_tokens=None,
                             temperature=0.6):
                return "Голосовой фолбэк."

        with patch("app.main.assistant_running", return_value=False), patch(
            "app.main.get_llm", return_value=FakeLLM()
        ):
            result = service.process_voice_turn(call["id"], "привет")

        assert result["reply"] == "Голосовой фолбэк."


class TestCallTtsVoice:
    PRIMARY = "en-US-AvaMultilingualNeural"
    FALLBACK = "en-US-EmmaMultilingualNeural"

    def _config(self, patched_config):
        patched_config["config"] = {
            "calls": dict(BASE_CONFIG["calls"]),
            "persona": {
                "character": "sakura",
                "name": "Сакура",
                "address": "сэмпай",
            },
            "tts": {
                "voice": self.PRIMARY,
                "voices": [self.PRIMARY, self.FALLBACK],
                "fallback_voices": [self.FALLBACK],
                "pitch": "+25Hz",
                "rate": 185,
                "gender": "female",
            },
        }
        return patched_config["config"]

    def test_stream_retries_primary_voice_before_fallback(
        self, patched_config
    ):
        raw = self._config(patched_config)
        primary = self.PRIMARY
        calls = []

        class FakeCommunicate:
            def __init__(self, **kwargs):
                self.voice = kwargs.get("voice", "")
                calls.append(self.voice)

            async def stream(self):
                attempts = sum(1 for v in calls if v == primary)
                if self.voice == primary and attempts < 3:
                    raise RuntimeError("NoAudioReceived")
                yield {"type": "audio", "data": b"ID3" + self.voice.encode()}

        fake = types.ModuleType("edge_tts")
        fake.Communicate = FakeCommunicate
        with patch.dict(sys.modules, {"edge_tts": fake}), patch.object(
            call_service, "TTS_RETRY_DELAY", 0
        ):
            chunks = list(
                call_service.get_call_service().iter_tts_chunks(
                    "Привет", raw
                )
            )
        assert b"".join(chunks) == b"ID3" + self.PRIMARY.encode()
        assert calls == [self.PRIMARY] * 3

    def test_stream_falls_back_after_three_primary_errors(
        self, patched_config
    ):
        raw = self._config(patched_config)
        primary = self.PRIMARY
        calls = []

        class FakeCommunicate:
            def __init__(self, **kwargs):
                self.voice = kwargs.get("voice", "")
                calls.append(self.voice)

            async def stream(self):
                if self.voice == primary:
                    raise RuntimeError("NoAudioReceived")
                yield {"type": "audio", "data": b"ID3" + self.voice.encode()}

        fake = types.ModuleType("edge_tts")
        fake.Communicate = FakeCommunicate
        with patch.dict(sys.modules, {"edge_tts": fake}), patch.object(
            call_service, "TTS_RETRY_DELAY", 0
        ):
            chunks = list(
                call_service.get_call_service().iter_tts_chunks(
                    "Привет", raw
                )
            )
        assert b"".join(chunks) == b"ID3" + self.FALLBACK.encode()
        assert calls == [self.PRIMARY] * 3 + [self.FALLBACK]

    def test_greeting_audio_retries_primary_voice(
        self, patched_config, tmp_path
    ):
        raw = self._config(patched_config)
        primary = self.PRIMARY
        calls = []

        class FakeCommunicate:
            def __init__(self, **kwargs):
                self.voice = kwargs.get("voice", "")
                calls.append(self.voice)

            async def save(self, path):
                if self.voice == primary:
                    raise RuntimeError("NoAudioReceived")
                with open(path, "wb") as handle:
                    handle.write(b"ID3" + self.voice.encode())

        fake = types.ModuleType("edge_tts")
        fake.Communicate = FakeCommunicate
        target = tmp_path / "call.mp3"
        with patch.dict(sys.modules, {"edge_tts": fake}), patch.object(
            call_service, "TTS_RETRY_DELAY", 0
        ):
            ok = call_service.get_call_service()._synthesize_audio(
                "Привет", target, raw
            )
        assert ok is True
        assert target.read_bytes() == b"ID3" + self.FALLBACK.encode()
        assert calls == [self.PRIMARY] * 3 + [self.FALLBACK]


class TestTaskTriggers:
    def test_explicit_flag_calls_once_on_complete(self, patched_config, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Запрос: сделай отчёт", meta={"call_on_finish": True})
        tasks.start(task_id)
        tasks.complete(task_id, "Отчёт готов")
        call = service.snapshot()
        assert call is not None
        assert call["reason"] == "task_done"
        assert "Отчёт готов" in call["text"]
        first_id = call["id"]

        # Повторный complete не создаёт новый звонок.
        tasks.complete(task_id, "Отчёт готов")
        assert service.snapshot()["id"] == first_id
        tasks.shutdown()

    def test_explicit_flag_on_fail(self, patched_config, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Сложная задача", meta={"call_on_finish": True})
        tasks.fail(task_id, "Ошибка сети")
        call = service.snapshot()
        assert call is not None
        assert call["reason"] == "task_failed"
        assert "с ошибкой" in call["text"]
        tasks.shutdown()

    def test_cancel_does_not_call(self, patched_config, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Задача", meta={"call_on_finish": True})
        tasks.start(task_id)
        tasks.cancel(task_id)
        assert service.snapshot() is None
        tasks.shutdown()

    def test_plain_command_without_flag_does_not_call(self, patched_config, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Запрос: привет", kind="command", meta={"source": "chat"})
        tasks.complete(task_id, "Привет")
        assert service.snapshot() is None
        tasks.shutdown()

    def test_background_task_auto_calls(self, patched_config, tmp_path):
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Фоновая задача", kind="background")
        tasks.complete(task_id, "готово")
        call = service.snapshot()
        assert call is not None
        assert "Фоновая задача" in call["text"]
        tasks.shutdown()

    def test_background_fail_respects_config(self, patched_config, tmp_path):
        patched_config["config"] = _config_with(on_task_failed=False)
        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        service = call_service.get_call_service()
        task_id = tasks.create("Фоновая задача", kind="background")
        tasks.fail(task_id, "сломалось")
        assert service.snapshot() is None
        tasks.shutdown()

    def test_call_when_done_tool_sets_task_flag(self, patched_config, tmp_path):
        from app.tools import call_tools
        from app.tools.base import ToolContext, ToolRegistry

        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        registry = ToolRegistry(context=ToolContext(tasks=tasks))
        call_tools.register(registry)
        task_id = tasks.create("Задача")
        tasks.start(task_id)
        with tasks.using_task(task_id):
            result = registry.execute("call_when_done", {"message": "Пора заканчивать"})
        assert "позвоню" in result.lower()
        task = tasks.get(task_id)
        assert task["meta"]["call_on_finish"] is True
        assert task["meta"]["call_message"] == "Пора заканчивать"
        tasks.shutdown()

    def test_call_when_done_without_task(self, patched_config, tmp_path):
        from app.tools import call_tools
        from app.tools.base import ToolContext, ToolRegistry

        tasks = TaskManager(path=tmp_path / "tasks.json", max_workers=1)
        registry = ToolRegistry(context=ToolContext(tasks=tasks))
        call_tools.register(registry)
        result = registry.execute("call_when_done", {})
        assert result.startswith("Ошибка")
        tasks.shutdown()


class TestCallTools:
    def test_call_me_tool(self, patched_config):
        from app.tools import call_tools
        from app.tools.base import ToolContext, ToolRegistry

        registry = ToolRegistry(context=ToolContext())
        call_tools.register(registry)
        result = registry.execute("call_me", {"message": "Проверка связи"})
        assert "Звоню" in result
        assert call_service.snapshot()["text"] == "Проверка связи"

    def test_call_me_when_disabled(self, patched_config):
        patched_config["config"] = _config_with(enabled=False)
        from app.tools import call_tools
        from app.tools.base import ToolContext, ToolRegistry

        registry = ToolRegistry(context=ToolContext())
        call_tools.register(registry)
        result = registry.execute("call_me", {})
        assert "отключены" in result

    def test_call_later_schedules(self, patched_config):
        from app.tools import call_tools
        from app.tools.base import ToolContext, ToolRegistry

        registry = ToolRegistry(context=ToolContext())
        call_tools.register(registry)
        with patch(
            "app.call_service.schedule_call",
            return_value={"scheduled": True, "delay_seconds": 120.0, "text": "Пора"},
        ) as scheduled:
            result = registry.execute(
                "call_later",
                {"seconds": 120, "message": "Пора"},
            )
        assert "запланирован" in result.lower()
        scheduled.assert_called_once()


class TestCallSettings:
    def test_update_settings_and_public(self, patched_config):
        settings = call_service.update_settings(
            {"enabled": False, "result_chars": 99999, "ringtone": "custom"}
        )
        assert settings["enabled"] is False
        assert settings["result_chars"] == 2000
        assert settings["ringtone"] == "custom"

    def test_update_settings_rejects_float_for_int(self, patched_config):
        with pytest.raises(ValueError):
            call_service.update_settings({"result_chars": "abc"})

    def test_bridge_call_settings_rpc(self, patched_config):
        bridge = UiBridge()
        result = bridge.get_call_settings()
        assert result["settings"]["enabled"] is True
        saved = bridge.save_call_settings({"settings": {"desktop_ring": False}})
        assert saved["settings"]["desktop_ring"] is False

    def test_bridge_test_call_force(self, patched_config):
        patched_config["config"] = _config_with(enabled=False)
        bridge = UiBridge()
        result = bridge.test_call({"message": "Тест связи"})
        assert result["ok"] is True
        assert result["call"]["text"] == "Тест связи"

    def test_bridge_call_answer_decline_end(self, patched_config):
        bridge = UiBridge()
        service = call_service.get_call_service()
        call = service.create_call("Тест", "Привет", force=True)
        with patch("app.main.speak_text_now", return_value=True):
            answered = bridge.call_answer({"call_id": call["id"]})
            assert answered["call"]["state"] == "answered"
            time.sleep(0.1)
        call2 = service.create_call("Тест 2", "Пока", force=True)
        declined = bridge.call_decline({"call_id": call2["id"]})
        assert declined["call"]["state"] == "declined"
        call3 = service.create_call("Тест 3", "Ещё", force=True)
        ended = bridge.call_end({"call_id": call3["id"]})
        assert ended["call"]["state"] == "ended"

    def test_all_call_methods_are_local_only(self):
        for method in (
            "get_call_settings",
            "save_call_settings",
            "test_call",
            "call_answer",
            "call_decline",
            "call_end",
        ):
            assert method in remote_server.LOCAL_ONLY_METHODS


class TestRemoteCallEndpoints:
    token = "call-test-token"

    def setup_method(self):
        call_service.reset_call_service()
        with remote_server._auth_lock:
            remote_server._auth_failures.clear()
        with patch.object(
            remote_server, "get_remote_token", return_value=self.token
        ), patch.object(
            remote_server,
            "_remote_policy",
            return_value=set(remote_server.READ_ONLY_METHODS),
        ):
            self.server = remote_server.RemoteServer(
                _FakeBridge(), port=0
            )
        self.server.start()
        self.host = self.server.host
        self.port = self.server.port

    def teardown_method(self):
        self.server.stop()
        call_service.reset_call_service()

    def _request(self, method, path, body=None, headers=None):
        connection = HTTPConnection(self.host, self.port, timeout=5)
        try:
            connection.request(
                method, path, body=body, headers=headers or {}
            )
            response = connection.getresponse()
            return (
                response.status,
                dict(response.getheaders()),
                response.read(),
            )
        finally:
            connection.close()

    def _auth_headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    def test_events_require_auth(self):
        status, _, _ = self._request("GET", "/call/events")
        assert status == 401
        status, _, _ = self._request(
            "POST",
            "/call/ack",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert status == 401

    def test_events_long_poll_receives_call(self):
        with patch.object(
            call_service.config_module,
            "read_config_file",
            return_value=_config_with(),
        ):
            service = call_service.get_call_service()
            call = service.create_call("Задача", "Готово")
            status, _, body = self._request(
                "GET",
                "/call/events?after=-1&wait=1",
                headers=self._auth_headers(),
            )
            assert status == 200
            data = json.loads(body)
            assert data["ok"] is True
            assert data["call"]["id"] == call["id"]
            assert data["call"]["state"] == "ringing"
            assert data["revision"] >= 1

            # Без нового изменения long-poll ждёт таймаут и возвращает то же.
            status, _, body = self._request(
                "GET",
                "/call/events?after=%d&wait=0.05" % data["revision"],
                headers=self._auth_headers(),
            )
            assert status == 200
            assert json.loads(body)["revision"] == data["revision"]

    def test_ack_answer_and_end(self):
        with patch.object(
            call_service.config_module,
            "read_config_file",
            return_value=_config_with(),
        ):
            service = call_service.get_call_service()
            call = service.create_call("Задача", "Готово")

            def ack(action):
                return self._request(
                    "POST",
                    "/call/ack",
                    body=json.dumps(
                        {"call_id": call["id"], "action": action}
                    ).encode("utf-8"),
                    headers={
                        **self._auth_headers(),
                        "Content-Type": "application/json",
                    },
                )

            status, _, body = ack("answered")
            assert status == 200
            assert json.loads(body)["call"]["state"] == "answered"
            status, _, body = ack("ended")
            assert status == 200
            assert json.loads(body)["call"]["state"] == "ended"

    def test_outgoing_and_voice_turn_endpoints(self):
        class FakeLLM:
            use_llm = True

            def ask_messages(self, messages, system=None, max_tokens=None,
                             temperature=0.6):
                return "Обсудим план: сначала проверим связь."

        with patch.object(
            call_service.config_module,
            "read_config_file",
            return_value=_config_with(),
        ), patch("app.main.get_llm", return_value=FakeLLM()):
            status, _, body = self._request(
                "POST",
                "/call/outgoing",
                body=b"{}",
                headers={
                    **self._auth_headers(),
                    "Content-Type": "application/json",
                },
            )
            assert status == 200
            data = json.loads(body)
            assert data["ok"] is True
            call = data["call"]
            assert call["state"] == "answered"
            assert call["direction"] == "to_pc"

            status, _, body = self._request(
                "POST",
                f"/call/turn?call_id={call['id']}",
                body=json.dumps(
                    {"call_id": call["id"], "text": "Обсудим план?"},
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={
                    **self._auth_headers(),
                    "Content-Type": "application/json; charset=utf-8",
                },
            )
            assert status == 200
            data = json.loads(body)
            assert data["ok"] is True
            assert data["transcript"] == "Обсудим план?"
            assert "план" in data["reply"]

            service = call_service.get_call_service()
            turn_id = service._register_tts("Ответ", {})
            with patch.object(
                service,
                "iter_tts_chunks",
                return_value=iter([b"ID3first", b"ID3second"]),
            ):
                status, headers, body = self._request(
                    "GET",
                    f"/call/tts/{turn_id}.mp3",
                    headers=self._auth_headers(),
                )
            assert status == 200
            assert headers.get("Content-Type") == "audio/mpeg"
            assert body == b"ID3firstID3second"
            status, headers, body = self._request(
                "GET",
                f"/call/tts/{turn_id}.mp3",
            )
            assert status == 401

            status, _, _ = self._request("POST", "/call/ack", body=b"{}")
            assert status == 401
            status, _, body = self._request(
                "POST",
                "/call/ack",
                body=json.dumps(
                    {"call_id": call["id"], "action": "ended"}
                ).encode("utf-8"),
                headers={
                    **self._auth_headers(),
                    "Content-Type": "application/json",
                },
            )
            assert status == 200
            assert json.loads(body)["call"]["state"] == "ended"

            status, _, body = self._request(
                "POST",
                "/call/turn",
                body=json.dumps(
                    {"call_id": call["id"], "text": "Ещё реплика"},
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={
                    **self._auth_headers(),
                    "Content-Type": "application/json; charset=utf-8",
                },
            )
            assert status == 409
            assert json.loads(body)["ok"] is False

    def test_outgoing_requires_auth(self):
        status, _, _ = self._request("POST", "/call/outgoing", body=b"{}")
        assert status == 401
        status, _, _ = self._request(
            "POST",
            "/call/turn?call_id=abcdef",
            body=b"audio",
            headers={"Content-Type": "audio/wav"},
        )
        assert status == 401

    def test_audio_download(self, tmp_path):
        with patch.object(
            call_service.config_module,
            "read_config_file",
            return_value=_config_with(),
        ):
            service = call_service.get_call_service()
            service.calls_dir = tmp_path
            call = service.create_call("Задача", "Готово")
            path = tmp_path / f"{call['id']}.mp3"
            path.write_bytes(b"ID3audio")
            status, headers, body = self._request(
                "GET",
                f"/call/audio/{call['id']}.mp3",
                headers=self._auth_headers(),
            )
            assert status == 200
            assert headers.get("Content-Type") == "audio/mpeg"
            assert body == b"ID3audio"
            status, _, _ = self._request(
                "GET", f"/call/audio/{call['id']}.mp3"
            )
            assert status == 401
