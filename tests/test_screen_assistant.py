"""Тесты сервиса мини-ассистента без реального экрана и сети."""

import threading
import time

from app import screen_assistant


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_split_chunks_respects_size():
    text = ("абзац " * 800).strip()
    chunks = screen_assistant.split_chunks(text, size=1000)
    assert chunks
    assert all(len(chunk) <= 1000 for chunk in chunks)


def test_extractive_summary_returns_markdown():
    text = (
        "Первое важное предложение про экран и окно. "
        "Второе предложение содержит детали и пояснения. "
        "Третье предложение тоже полезно для краткого пересказа."
    )
    summary = screen_assistant.extractive_summary(text)
    assert "**Кратко:**" in summary
    assert "предложение" in summary


def test_pick_relevant_chunks_prefers_question_terms():
    text = (
        "Собаки любят гулять в парке. "
        "Кошки спят на диване. "
        "Python используется для написания кода."
    )
    picked = screen_assistant.pick_relevant_chunks(
        text,
        "Где говорится про Python?",
        limit=1,
        chunk_chars=40,
    )
    assert "Python" in picked


def test_find_tessdata_dir(tmp_path, monkeypatch):
    tessdata = tmp_path / "tools" / "tesseract" / "tessdata"
    tessdata.mkdir(parents=True)
    (tessdata / "eng.traineddata").write_bytes(b"x")
    monkeypatch.setattr(screen_assistant, "BASE_DIR", tmp_path)
    monkeypatch.setattr(
        screen_assistant,
        "find_tesseract",
        lambda settings=None: "",
    )
    assert screen_assistant.find_tessdata_dir({}) == str(tessdata)


def test_find_tessdata_dir_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(screen_assistant, "BASE_DIR", tmp_path)
    monkeypatch.setattr(
        screen_assistant,
        "find_tesseract",
        lambda settings=None: "",
    )
    assert screen_assistant.find_tessdata_dir({}) == ""


def test_tesseract_status_uses_finder(monkeypatch):
    monkeypatch.setattr(
        screen_assistant,
        "find_tesseract",
        lambda settings=None: r"C:\Tesseract\tesseract.exe",
    )
    status = screen_assistant.tesseract_status()
    assert status["available"] is True
    assert "tesseract.exe" in status["path"]


def test_job_lifecycle(monkeypatch):
    assistant = screen_assistant.ScreenAssistant()
    assistant._publish = lambda *args, **kwargs: None
    monkeypatch.setattr(
        assistant,
        "_run_action",
        lambda job: {
            "text": "готово",
            "meta": {"engine": "test"},
            "engine": "test",
        },
    )
    try:
        response = assistant.submit("chat", {"text": "привет"})
        job_id = response["job_id"]
        assert _wait_for(
            lambda: assistant.get_result(job_id)["job"]["status"] == "done"
        )
        data = assistant.get_result(job_id)
        assert data["ok"] is True
        assert data["result"]["text"] == "готово"
    finally:
        assistant.stop()


def test_cancel_current_job(monkeypatch):
    assistant = screen_assistant.ScreenAssistant()
    assistant._publish = lambda *args, **kwargs: None
    started = threading.Event()
    release = threading.Event()

    def slow(job):
        started.set()
        release.wait(2.0)
        return {"text": "поздно", "meta": {}, "engine": "test"}

    monkeypatch.setattr(assistant, "_run_action", slow)
    try:
        job_id = assistant.submit("chat", {"text": "долго"})["job_id"]
        assert started.wait(1.0)
        assistant.cancel(job_id)
        release.set()
        assert _wait_for(
            lambda: assistant.get_result(job_id)["job"]["status"]
            in {"cancelled", "done"}
        )
        assert (
            assistant.get_result(job_id)["job"]["status"] == "cancelled"
        )
    finally:
        assistant.stop()


def test_cancel_unknown_job_raises():
    assistant = screen_assistant.ScreenAssistant()
    try:
        assistant.cancel("nope")
    except ValueError:
        return
    finally:
        assistant.stop()
    raise AssertionError("ожидался ValueError")


def test_update_settings_saves_only_known_keys(monkeypatch):
    assistant = screen_assistant.ScreenAssistant()
    captured = {}
    monkeypatch.setattr(
        screen_assistant.config_module,
        "save_screen_assistant_config",
        lambda updates: captured.update(updates),
    )
    monkeypatch.setattr(
        assistant,
        "settings",
        lambda: {"enabled": True, "width": 420},
    )
    assistant.update_settings(
        {"width": 500, "unknown": "x", "opacity": 1.4}
    )
    assert captured["width"] == 500
    assert "unknown" not in captured
    assert captured["opacity"] == 1.0


def test_submit_rejects_unknown_action():
    assistant = screen_assistant.ScreenAssistant()
    try:
        assistant.submit("hack")
    except ValueError:
        return
    finally:
        assistant.stop()
    raise AssertionError("ожидался ValueError")
