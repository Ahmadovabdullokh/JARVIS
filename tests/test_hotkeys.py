"""Тесты горячих клавиш, независимых от раскладки клавиатуры."""

from types import SimpleNamespace

import pytest

from app.hotkeys import HotkeyListener, event_vk, parse_hotkey


def _vk_key(vk, char=None):
    return SimpleNamespace(vk=vk, char=char)


def _modifier_key(vk):
    """Имитация pynput Key.ctrl_l / Key.alt_l (vk лежит в .value)."""
    return SimpleNamespace(value=SimpleNamespace(vk=vk))


class TestParseHotkey:

    def test_letters_use_virtual_key_codes(self):
        parsed = parse_hotkey("<ctrl>+<alt>+s")
        assert len(parsed) == 3
        assert {0xA2, 0xA3}.issubset(parsed[0])
        assert {0xA4, 0xA5}.issubset(parsed[1])
        assert parsed[2] == frozenset({0x53})

    def test_vk_number_syntax_matches_letter(self):
        assert parse_hotkey("<ctrl>+<alt>+<83>") == parse_hotkey(
            "<ctrl>+<alt>+s"
        )

    def test_named_and_function_keys(self):
        assert parse_hotkey("<ctrl>+<shift>+<f5>") == (
            parse_hotkey("<ctrl>")[0],
            parse_hotkey("<shift>")[0],
            frozenset({0x74}),  # VK_F5
        )
        assert parse_hotkey("<ctrl>+<alt>+<space>")[2] == frozenset({0x20})

    @pytest.mark.parametrize(
        "value", ["", "   ", "<ctrl>+<unknown>", "<ctrl>+<999>", "ctrl+s"]
    )
    def test_invalid_combinations_raise(self, value):
        with pytest.raises(ValueError):
            parse_hotkey(value)


class TestHotkeyListener:

    def test_russian_layout_key_triggers_by_vk(self):
        fired = []
        listener = HotkeyListener(
            {"<ctrl>+<alt>+s": lambda: fired.append("toggle")}
        )
        listener.press(_modifier_key(0xA2))  # Ctrl
        listener.press(_modifier_key(0xA4))  # Alt
        # При русской раскладке S приходит с char='ы', но vk=0x53.
        listener.press(_vk_key(0x53, "ы"))
        assert fired == ["toggle"]

        # Автоповтор удерживаемой клавиши не должен срабатывать повторно.
        listener.press(_vk_key(0x53, "ы"))
        assert fired == ["toggle"]

        listener.release(_vk_key(0x53, "ы"))
        listener.press(_vk_key(0x53, "ы"))
        assert fired == ["toggle", "toggle"]

    def test_injected_events_are_ignored(self):
        fired = []
        listener = HotkeyListener({"<ctrl>+<alt>+s": lambda: fired.append(1)})
        listener.press(_modifier_key(0xA2), injected=True)
        listener.press(_modifier_key(0xA4), injected=True)
        listener.press(_vk_key(0x53, "s"), injected=True)
        assert fired == []

    def test_invalid_hotkey_is_skipped_but_valid_kept(self):
        fired = []
        listener = HotkeyListener(
            {
                "ctrl+s": lambda: fired.append("bad"),
                "<ctrl>+<alt>+s": lambda: fired.append("good"),
            }
        )
        assert listener.combinations == ["<ctrl>+<alt>+s"]
        listener.press(_modifier_key(0xA2))
        listener.press(_modifier_key(0xA4))
        listener.press(_vk_key(0x53, "s"))
        assert fired == ["good"]

    def test_emergency_hotkey_with_cyrillic_layout(self):
        fired = []
        listener = HotkeyListener(
            {"<ctrl>+<alt>+j": lambda: fired.append("stop")}
        )
        listener.press(_modifier_key(0xA2))
        listener.press(_modifier_key(0xA5))  # правый Alt
        listener.press(_vk_key(0x4A, "о"))  # J в русской раскладке
        assert fired == ["stop"]

    def test_event_vk_handles_key_enum_and_keycode(self):
        assert event_vk(_modifier_key(0xA2)) == 0xA2
        assert event_vk(_vk_key(0x53, "ы")) == 0x53
        assert event_vk(SimpleNamespace()) is None
