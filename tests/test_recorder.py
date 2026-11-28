"""Тесты записи и воспроизведения действий."""

import json

from app.recorder import Recorder, _key_to_text, _slug


class FakeMouse:
    instances = []

    def __init__(self):
        self.calls = []
        self.position = (0, 0)
        FakeMouse.instances.append(self)

    def press(self, button):
        self.calls.append(("press", button))

    def release(self, button):
        self.calls.append(("release", button))

    def scroll(self, dx, dy):
        self.calls.append(("scroll", dx, dy))


class FakeKeyboard:
    instances = []

    def __init__(self):
        self.calls = []
        FakeKeyboard.instances.append(self)

    def press(self, key):
        self.calls.append(("press", key))

    def release(self, key):
        self.calls.append(("release", key))


def write_recording(folder, name, events):
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": name,
        "created_at": 1.0,
        "duration": events[-1]["t"] if events else 0,
        "events": events,
    }
    (folder / (_slug(name) + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def test_slug_is_safe():
    assert _slug("Мой сценарий / 1") == "Мой_сценарий_1"
    assert _slug("") == "recording"


def test_list_load_delete(tmp_path):
    write_recording(
        tmp_path,
        "Утро",
        [{"t": 0.0, "type": "move", "x": 10, "y": 20}],
    )
    recorder = Recorder(tmp_path)
    items = recorder.list()
    assert len(items) == 1
    assert items[0]["name"] == "Утро"
    assert recorder.load("Утро")["events"][0]["x"] == 10
    assert recorder.delete("Утро") is True
    assert recorder.delete("Утро") is False
    assert recorder.list() == []


def test_replay_calls_controllers(tmp_path, monkeypatch):
    events = [
        {"t": 0.0, "type": "move", "x": 5, "y": 6},
        {"t": 0.0, "type": "click", "x": 7, "y": 8,
         "button": "left", "pressed": True},
        {"t": 0.0, "type": "click", "x": 7, "y": 8,
         "button": "left", "pressed": False},
        {"t": 0.0, "type": "scroll", "x": 7, "y": 8, "dx": 0, "dy": -2},
        {"t": 0.0, "type": "key", "key": "a", "pressed": True},
        {"t": 0.0, "type": "key", "key": "a", "pressed": False},
    ]
    write_recording(tmp_path, "Клик", events)
    FakeMouse.instances.clear()
    FakeKeyboard.instances.clear()

    import pynput.keyboard as keyboard_module
    import pynput.mouse as mouse_module

    monkeypatch.setattr(mouse_module, "Controller", FakeMouse)
    monkeypatch.setattr(keyboard_module, "Controller", FakeKeyboard)

    recorder = Recorder(tmp_path)
    result = recorder.replay("Клик", speed=1000)
    assert result["events"] == len(events)
    mouse = FakeMouse.instances[0]
    keyboard = FakeKeyboard.instances[0]
    assert ("scroll", 0, -2) in mouse.calls
    assert len(mouse.calls) == 3  # press, release, scroll
    assert len(keyboard.calls) == 2


def test_special_key_text_roundtrip():
    from pynput.keyboard import Key

    assert _key_to_text(Key.enter) == "Key.enter"
    assert _key_to_text(type("K", (), {"char": "a"})()) == "a"
