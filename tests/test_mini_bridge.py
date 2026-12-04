"""Тесты RPC мини-ассистента и запрета удалённого доступа."""

import json
from http.client import HTTPConnection
from unittest.mock import patch

from app import remote_server, ui_bridge
from app.ui_bridge import UiBridge


class FakeAssistant:
    def __init__(self):
        self.calls = []
        self.settings = {"enabled": True, "width": 420}

    def bootstrap(self):
        return {
            "enabled": True,
            "settings": self.settings,
            "engines": {"ocr": {"available": False}},
            "busy": False,
            "last_result": None,
        }

    def submit(self, action, options):
        self.calls.append(("submit", action, options))
        return {"job_id": "job-1", "action": action}

    def cancel(self, job_id=None):
        self.calls.append(("cancel", job_id))
        return {"cancelled": True, "jobs": [job_id] if job_id else []}

    def state(self):
        return {"busy": False, "last_result": None, "settings": self.settings}

    def get_result(self, job_id=None):
        return {"ok": True, "job": {"job_id": job_id}, "result": None}

    def update_settings(self, updates):
        self.settings.update(updates)
        return self.settings


def _bridge_with_fake(monkeypatch):
    fake = FakeAssistant()
    monkeypatch.setattr(
        UiBridge,
        "_assistant",
        staticmethod(lambda: fake),
    )
    return UiBridge(), fake


def test_mini_action_delegates(monkeypatch):
    bridge, fake = _bridge_with_fake(monkeypatch)
    result = bridge.mini_action(
        {"action": "chat", "options": {"text": "привет"}}
    )
    assert result["job_id"] == "job-1"
    assert fake.calls[-1] == (
        "submit",
        "chat",
        {"text": "привет"},
    )


def test_mini_action_uses_flat_payload(monkeypatch):
    bridge, fake = _bridge_with_fake(monkeypatch)
    bridge.mini_action({"action": "read_page", "region": "full"})
    assert fake.calls[-1] == (
        "submit",
        "read_page",
        {"region": "full"},
    )


def test_mini_bootstrap_and_state(monkeypatch):
    bridge, _fake = _bridge_with_fake(monkeypatch)
    assert bridge.mini_bootstrap()["enabled"] is True
    assert bridge.mini_state({})["busy"] is False


def test_mini_settings_updates(monkeypatch):
    bridge, fake = _bridge_with_fake(monkeypatch)
    result = bridge.mini_settings({"settings": {"width": 500}})
    assert result["settings"]["width"] == 500
    assert fake.settings["width"] == 500


def test_mini_copy_uses_clipboard(monkeypatch):
    bridge, _fake = _bridge_with_fake(monkeypatch)
    copied = []
    monkeypatch.setattr(
        "pyperclip.copy",
        lambda text: copied.append(text),
    )
    result = bridge.mini_copy({"text": "текст"})
    assert result["ok"] is True
    assert copied == ["текст"]


def test_mini_speak_and_stop(monkeypatch):
    bridge, _fake = _bridge_with_fake(monkeypatch)
    from app import main as main_module

    monkeypatch.setattr(
        main_module, "speak_text_now", lambda text: True
    )
    monkeypatch.setattr(
        main_module, "cancel_running_tasks", lambda: True
    )
    monkeypatch.setattr(main_module, "stop_speaking", lambda: True)
    assert bridge.mini_speak({"text": "привет"})["ok"] is True
    assert bridge.mini_stop_agent()["cancelled"] is True


def test_mini_events_only_returns_events(monkeypatch):
    bridge, _fake = _bridge_with_fake(monkeypatch)
    monkeypatch.setattr(
        ui_bridge,
        "drain_ui_events",
        lambda after_seq=0: [
            (1, "screen_assistant_progress", {"percent": 50})
        ],
    )
    monkeypatch.setattr(
        UiBridge,
        "_snapshot",
        lambda self, force=False: {},
    )
    data = bridge.mini_events()
    assert data["events"][0]["type"] == "screen_assistant_progress"


def test_handle_dispatches_mini_action(monkeypatch):
    bridge, fake = _bridge_with_fake(monkeypatch)
    result = bridge.handle(
        "mini_action",
        {"action": "explain_screen", "region": "active"},
        consumer="mini",
    )
    assert result["job_id"] == "job-1"
    assert fake.calls


def test_all_mini_methods_are_local_only():
    for method in (
        "mini_bootstrap",
        "mini_action",
        "mini_cancel",
        "mini_state",
        "mini_events",
        "mini_result",
        "mini_settings",
        "mini_speak",
        "mini_stop_agent",
        "mini_copy",
        "mini_window",
        "mini_open_main",
    ):
        assert method in remote_server.LOCAL_ONLY_METHODS


class FakeBridge:
    def __init__(self):
        self.calls = []

    def handle(self, method, payload, consumer="remote"):
        self.calls.append((method, payload, consumer))
        return {"method": method}


class TestMiniRemoteBlocked:
    TOKEN = "test-token"

    def setup_method(self):
        with remote_server._auth_lock:
            remote_server._auth_failures.clear()
        self.bridge = FakeBridge()
        self.patches = [
            patch.object(
                remote_server,
                "get_remote_token",
                return_value=self.TOKEN,
            ),
            patch.object(
                remote_server,
                "_remote_policy",
                return_value=None,
            ),
        ]
        for patcher in self.patches:
            patcher.start()
        self.server = remote_server.RemoteServer(
            self.bridge,
            host="127.0.0.1",
            port=0,
        )
        self.server.start()

    def teardown_method(self):
        self.server.stop()
        for patcher in self.patches:
            patcher.stop()

    def test_mini_action_is_rejected_remotely(self):
        conn = HTTPConnection(
            "127.0.0.1", self.server.port, timeout=5
        )
        try:
            conn.request(
                "POST",
                "/rpc",
                body=json.dumps(
                    {
                        "type": "jarvis_request",
                        "id": "1",
                        "method": "mini_action",
                        "payload": {"action": "read_page"},
                    }
                ),
                headers={
                    "Authorization": "Bearer " + self.TOKEN,
                    "Content-Type": "application/json",
                },
            )
            response = conn.getresponse()
            payload = json.loads(response.read())
            assert response.status == 403
            assert payload["ok"] is False
            assert self.bridge.calls == []
        finally:
            conn.close()
