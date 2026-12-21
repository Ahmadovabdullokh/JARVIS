import unittest
from unittest.mock import patch

from app import call_service
from app import main as assistant_main
from app.status import get_status
from app.ui_bridge import UiBridge


class _FakeListener:
    def __init__(self):
        self.mic_disabled = False
        self.closed = 0

    def close_meter(self):
        self.closed += 1


class MicrophoneToggleTests(unittest.TestCase):
    def tearDown(self):
        assistant_main.set_call_microphone_muted(False)
        assistant_main.set_microphone_enabled(True)

    def test_set_and_toggle_microphone_state(self):
        self.assertTrue(assistant_main.microphone_enabled())

        self.assertFalse(assistant_main.set_microphone_enabled(False))
        self.assertFalse(assistant_main.microphone_enabled())
        self.assertEqual(get_status(), "mic_off")

        self.assertTrue(assistant_main.toggle_microphone())
        self.assertTrue(assistant_main.microphone_enabled())
        self.assertEqual(get_status(), "listening")

    def test_bridge_exposes_microphone_toggle(self):
        bridge = UiBridge()
        result = bridge.set_microphone({"enabled": False})
        self.assertEqual(result, {"enabled": False})
        self.assertFalse(assistant_main.microphone_enabled())

        result = bridge.set_microphone({})
        self.assertEqual(result, {"enabled": True})
        self.assertTrue(assistant_main.microphone_enabled())


class CallMicrophoneMuteTests(unittest.TestCase):
    def setUp(self):
        call_service.reset_call_service()
        self._old_listener = assistant_main._LISTENER
        self._old_mic_enabled = assistant_main._MIC_ENABLED
        self.fake_listener = _FakeListener()
        assistant_main._LISTENER = self.fake_listener
        assistant_main.set_call_microphone_muted(False)
        assistant_main.set_microphone_enabled(True)

        self.config_patch = patch.object(
            call_service.config_module,
            "read_config_file",
            return_value={
                "calls": {
                    "enabled": True,
                    "audio": False,
                    "ring_timeout_seconds": 30,
                }
            },
        )
        self.config_patch.start()
        call_service.subscribe_events(assistant_main._on_call_service_event)

    def tearDown(self):
        call_service.unsubscribe_events(assistant_main._on_call_service_event)
        call_service.reset_call_service()
        self.config_patch.stop()
        assistant_main._LISTENER = self._old_listener
        assistant_main._MIC_ENABLED = self._old_mic_enabled
        assistant_main.set_call_microphone_muted(False)
        assistant_main.set_microphone_enabled(True)

    def test_incoming_call_mutes_pc_microphone_and_restores_after_end(self):
        call = call_service.create_call("Тест", "Привет", force=True)
        self.assertIsNotNone(call)
        self.assertTrue(assistant_main.call_microphone_muted())
        self.assertFalse(assistant_main.microphone_enabled())
        self.assertTrue(self.fake_listener.mic_disabled)
        self.assertGreaterEqual(self.fake_listener.closed, 1)
        self.assertEqual(get_status(), "mic_off")

        call_service.end_call(call["id"])
        self.assertFalse(assistant_main.call_microphone_muted())
        self.assertTrue(assistant_main.microphone_enabled())
        self.assertFalse(self.fake_listener.mic_disabled)
        self.assertEqual(get_status(), "listening")

    def test_phone_call_to_pc_mutes_pc_microphone(self):
        call = call_service.start_outgoing_call(by="android")
        self.assertIsNotNone(call)
        self.assertEqual(call["direction"], "to_pc")
        self.assertFalse(assistant_main.microphone_enabled())
        self.assertTrue(self.fake_listener.mic_disabled)

        call_service.end_call(call["id"])
        self.assertTrue(assistant_main.microphone_enabled())
        self.assertFalse(self.fake_listener.mic_disabled)

    def test_declined_ringing_call_restores_microphone(self):
        call = call_service.create_call("Тест", "Привет", force=True)
        self.assertFalse(assistant_main.microphone_enabled())
        call_service.decline_call(call["id"])
        self.assertTrue(assistant_main.microphone_enabled())

    def test_disabled_microphone_stays_off_after_call(self):
        self.assertFalse(assistant_main.set_microphone_enabled(False))
        call = call_service.create_call("Тест", "Привет", force=True)
        self.assertFalse(assistant_main.microphone_enabled())
        call_service.end_call(call["id"])
        self.assertFalse(assistant_main.microphone_enabled())
        self.assertTrue(self.fake_listener.mic_disabled)
        self.assertEqual(get_status(), "mic_off")

    def test_microphone_cannot_be_enabled_during_call(self):
        call = call_service.create_call("Тест", "Привет", force=True)
        self.assertFalse(assistant_main.microphone_enabled())
        self.assertFalse(assistant_main.set_microphone_enabled(True))
        self.assertFalse(assistant_main.toggle_microphone())
        self.assertTrue(self.fake_listener.mic_disabled)

        bridge = UiBridge()
        result = bridge.set_microphone({"enabled": True})
        self.assertEqual(result, {"enabled": False})

        call_service.end_call(call["id"])
        self.assertTrue(assistant_main.microphone_enabled())
        self.assertFalse(self.fake_listener.mic_disabled)


if __name__ == "__main__":
    unittest.main()
