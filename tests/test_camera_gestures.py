"""Тесты камеры и классификатора жестов без реального оборудования."""

import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app import gestures
from app.camera_service import (
    QUALITY_PRESETS,
    CameraService,
    _backend_candidates,
    _mask_url,
    load_camera_settings,
)


def _lm(x, y, z=0.0):
    return SimpleNamespace(x=x, y=y, z=z)


def _open_hand():
    return [
        _lm(0.50, 0.90),
        _lm(0.42, 0.82),
        _lm(0.38, 0.76),
        _lm(0.34, 0.70),
        _lm(0.30, 0.64),
        _lm(0.46, 0.68),
        _lm(0.46, 0.58),
        _lm(0.46, 0.52),
        _lm(0.46, 0.46),
        _lm(0.50, 0.67),
        _lm(0.50, 0.55),
        _lm(0.50, 0.48),
        _lm(0.50, 0.41),
        _lm(0.54, 0.68),
        _lm(0.54, 0.58),
        _lm(0.54, 0.52),
        _lm(0.54, 0.46),
        _lm(0.58, 0.70),
        _lm(0.58, 0.62),
        _lm(0.58, 0.57),
        _lm(0.58, 0.52),
    ]


def _hand_with_fingers(*extended):
    """Строит ладонь, где указанные пальцы выпрямлены, остальные согнуты.

    Порядок: thumb, index, middle, ring, pinky.
    """

    hand = _open_hand()
    # Для согнутых пальцев приближаем tip к ладони и опускаем ниже PIP.
    folds = {
        1: (0.44, 0.80),  # thumb tip
        2: (0.46, 0.72),  # index tip
        3: (0.50, 0.72),  # middle tip
        4: (0.54, 0.73),  # ring tip
        5: (0.58, 0.74),  # pinky tip
    }
    tips = {1: 4, 2: 8, 3: 12, 4: 16, 5: 20}
    for number in range(1, 6):
        if number not in extended:
            x, y = folds[number]
            hand[tips[number]] = _lm(x, y)
    if 1 not in extended:
        hand[4] = _lm(0.44, 0.78)
    return hand


class GestureClassifierTests(unittest.TestCase):
    def test_open_palm(self):
        label, fingers, _ = gestures._gesture_from_landmarks(
            _open_hand(), None
        )
        self.assertEqual(label, "open_palm")
        self.assertTrue(all(fingers[:4]))

    def test_fist(self):
        label, fingers, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(), None
        )
        self.assertEqual(label, "fist")
        self.assertFalse(any(fingers))

    def test_point(self):
        label, _, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(2), None
        )
        self.assertEqual(label, "point")

    def test_peace(self):
        label, _, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(2, 3), None
        )
        self.assertEqual(label, "peace")

    def test_ok(self):
        hand = _hand_with_fingers(3, 4, 5)
        hand[4] = _lm(0.46, 0.70)
        hand[8] = _lm(0.47, 0.71)
        label, _, _ = gestures._gesture_from_landmarks(hand, None)
        self.assertEqual(label, "ok")

    def test_thumbs_up(self):
        label, _, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(1), None
        )
        self.assertEqual(label, "thumbs_up")

    def test_thumbs_down(self):
        hand = _hand_with_fingers(1)
        hand[4] = _lm(0.34, 0.98)
        hand[3] = _lm(0.38, 0.88)
        hand[2] = _lm(0.40, 0.80)
        label, _, _ = gestures._gesture_from_landmarks(hand, None)
        self.assertEqual(label, "thumbs_down")

    def test_swipe_right(self):
        now = time.monotonic()
        history = [
            (now - 0.30, 0.30, 0.50),
            (now - 0.15, 0.45, 0.50),
            (now, 0.65, 0.50),
        ]
        label, _, _ = gestures._gesture_from_landmarks(
            _open_hand(), history
        )
        self.assertEqual(label, "swipe_right")

    def test_swipe_left(self):
        now = time.monotonic()
        history = [
            (now - 0.30, 0.70, 0.50),
            (now - 0.15, 0.55, 0.50),
            (now, 0.35, 0.50),
        ]
        label, _, _ = gestures._gesture_from_landmarks(
            _open_hand(), history
        )
        self.assertEqual(label, "swipe_left")

    def test_default_actions_are_safe(self):
        self.assertEqual(
            gestures.DEFAULT_ACTIONS["point"]["kind"], "none"
        )
        self.assertNotIn(
            "shutdown",
            {
                str(action.get("action"))
                for action in gestures.DEFAULT_ACTIONS.values()
            },
        )

    def test_pinch_recognized_at_realistic_distance(self):
        # На реальной камере подушечки не соприкасаются идеально:
        # расстояние ~0.05 при ладони ~0.29 даёт ratio ≈ 0.18.
        hand = _hand_with_fingers(1, 2)
        hand[4] = _lm(0.46, 0.51)
        label, _, ratio = gestures._gesture_from_landmarks(hand, None)
        self.assertEqual(label, "pinch")
        self.assertLess(ratio, gestures.PINCH_TOUCH)

    def test_fist_with_thumb_over_fingers_is_not_pinch(self):
        # Кулак: большой палец лежит поверх указательного, кончики близко,
        # но указательный прижат к ладони — это не щипок.
        hand = _hand_with_fingers()
        hand[4] = _lm(0.47, 0.71)
        label, _, ratio = gestures._gesture_from_landmarks(hand, None)
        self.assertEqual(label, "fist")
        self.assertLess(ratio, gestures.PINCH_TOUCH)
        self.assertLess(
            gestures._index_reach(hand), gestures.PINCH_MIN_REACH
        )

    def test_pinch_ratio_respects_frame_aspect(self):
        hand = _hand_with_fingers(2)
        hand[4] = _lm(0.42, 0.46)
        square = gestures._pinch_ratio(hand, 1.0)
        wide = gestures._pinch_ratio(hand, 16 / 9)
        # Горизонтальное расстояние на широком кадре весит больше.
        self.assertGreater(wide, square)

    def test_extra_static_gestures(self):
        label, _, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(1, 2), None
        )
        self.assertEqual(label, "l_shape")
        label, _, _ = gestures._gesture_from_landmarks(
            _hand_with_fingers(2, 5), None
        )
        self.assertEqual(label, "rock")
        hand = _hand_with_fingers(1, 5)
        hand[4] = _lm(0.30, 0.70)
        label, _, _ = gestures._gesture_from_landmarks(hand, None)
        self.assertEqual(label, "shaka")

    def test_circle_gesture(self):
        now = time.monotonic()
        history = [
            (now - 0.8, 0.5, 0.3),
            (now - 0.65, 0.6, 0.4),
            (now - 0.5, 0.65, 0.55),
            (now - 0.35, 0.55, 0.68),
            (now - 0.2, 0.4, 0.65),
            (now - 0.1, 0.31, 0.5),
            (now, 0.36, 0.34),
        ]
        label, _, _ = gestures._gesture_from_landmarks(
            _open_hand(), history
        )
        self.assertIn(label, {"circle_cw", "circle_ccw"})

    def test_two_hand_frame(self):
        hand = _hand_with_fingers(1, 2)
        left = [
            _lm(0.18 + (point.x - 0.5) * 0.3, point.y)
            for point in hand
        ]
        right = [
            _lm(0.78 + (point.x - 0.5) * 0.3, point.y)
            for point in hand
        ]
        label = gestures._two_hand_gesture(
            [left, right], None, {"zoom_ratio": 0.12, "rotate_degrees": 18}
        )
        self.assertEqual(label, "frame")

    def test_profile_defaults(self):
        for name in (
            "media",
            "jarvis",
            "pointer",
            "windows",
            "presentation",
            "marvel",
        ):
            self.assertIn(name, gestures.DEFAULT_PROFILES)
        self.assertEqual(
            gestures.DEFAULT_PROFILES["pointer"]["point"]["kind"],
            "pointer",
        )
        self.assertEqual(gestures.DEFAULT_SETTINGS["profile"], "marvel")

    def test_marvel_covers_every_gesture(self):
        self.assertEqual(
            set(gestures.MARVEL_ACTIONS), set(gestures.GESTURE_LABELS)
        )
        for name, action in gestures.MARVEL_ACTIONS.items():
            with self.subTest(gesture=name):
                self.assertIsInstance(action, dict)
                self.assertNotEqual(action.get("kind"), "none")
                self.assertIn(
                    action.get("kind"),
                    {"action", "pointer", "window", "macro"},
                )

    def test_marvel_actions_have_labels(self):
        self.assertEqual(
            gestures._action_label(gestures.MARVEL_ACTIONS["swipe_left"]),
            "окно влево",
        )
        self.assertEqual(
            gestures._action_label(gestures.MARVEL_ACTIONS["pinch"]),
            "захват / клик",
        )
        self.assertEqual(
            gestures._action_label(gestures.MARVEL_ACTIONS["stop"]),
            "комбо",
        )
        self.assertEqual(
            gestures._action_name(gestures.MARVEL_ACTIONS["rotate_cw"]),
            "desktop_right",
        )
        self.assertEqual(
            gestures._action_name(gestures.MARVEL_ACTIONS["rotate_ccw"]),
            "desktop_left",
        )

    def test_profile_migrates_to_marvel(self):
        config = {"gestures": {"profile": "windows"}}
        with patch.object(
            gestures.config_module,
            "read_config_file",
            return_value=config,
        ):
            settings = gestures.load_gesture_settings()
        self.assertEqual(settings["profile"], "marvel")
        self.assertIs(settings["actions"], settings["profiles"]["marvel"])
        self.assertTrue(settings["pointer"]["grab_windows"])
        self.assertTrue(settings["pointer"]["enabled"])

    def test_unknown_profile_falls_back_to_marvel(self):
        config = {"gestures": {"profile": "nope"}}
        with patch.object(
            gestures.config_module,
            "read_config_file",
            return_value=config,
        ):
            settings = gestures.load_gesture_settings()
        self.assertEqual(settings["profile"], "marvel")


class PointerGatingTests(unittest.TestCase):
    def test_marvel_pointer_follows_enabled_flag(self):
        service = gestures.GestureService()
        service._settings = {
            "profile": "marvel",
            "pointer": {"enabled": True},
        }
        self.assertTrue(service._pointer_allowed())
        service._settings["pointer"]["enabled"] = False
        self.assertFalse(service._pointer_allowed())

        service._settings["profile"] = "media"
        service._settings["pointer"]["enabled"] = True
        self.assertFalse(service._pointer_allowed())


class PointerMotionTests(unittest.TestCase):
    def _service(self, **pointer):
        service = gestures.GestureService()
        settings = {
            "enabled": True,
            "smoothing": 0.55,
            "dead_zone": 0.004,
            "sensitivity": 1.5,
            "click_cooldown_ms": 350,
            "arm_ms": 0,
            "scroll_speed": 3,
            "optical_flow": False,
            "grab_windows": False,
        }
        settings.update(pointer)
        service._settings = {
            "profile": "marvel",
            "pointer": settings,
            "speak_actions": False,
        }
        return service

    def test_pointer_uses_sensitivity_and_catches_up_fast(self):
        service = self._service()
        hand = _hand_with_fingers(2)
        hand[8] = _lm(0.70, 0.50)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo") as move_to,
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            action = service._pointer_update(hand, "point", frame, 1.0)
        self.assertEqual(action, "move")
        # 0.5 + (0.7 - 0.5) * 1.5 = 0.8; быстрое движение догоняется
        # почти сразу (alpha 0.92), а не за десяток кадров.
        self.assertGreater(service._pointer_x, 0.77)
        self.assertLessEqual(service._pointer_x, 0.80)
        self.assertTrue(move_to.called)

    def test_pinch_hysteresis_keeps_grab_between_frames(self):
        service = self._service()
        hand = _hand_with_fingers(2)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        service._grab_begin = lambda x, y: False
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo"),
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            service._pointer_update(hand, "point", frame, 0.20)
            self.assertTrue(service._pointer_pinched)
            # 0.30 выше порога старта, но ниже порога отпускания.
            service._pointer_update(hand, "point", frame, 0.30)
            self.assertTrue(service._pointer_pinched)
            service._pointer_update(hand, "point", frame, 0.50)
            self.assertFalse(service._pointer_pinched)

    def test_collapsed_index_in_fist_does_not_start_pinch(self):
        service = self._service()
        hand = _hand_with_fingers()
        hand[4] = _lm(0.47, 0.71)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo"),
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            action = service._pointer_update(hand, "fist", frame, 0.05)
        self.assertEqual(action, "pause")
        self.assertFalse(service._pointer_pinched)

    def test_pointer_waits_for_stable_point(self):
        service = self._service(arm_ms=250)
        hand = _hand_with_fingers(2)
        hand[8] = _lm(0.70, 0.50)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo") as move_to,
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            first = service._pointer_update(hand, "point", frame, 1.0)
            self.assertEqual(first, "")
            self.assertFalse(move_to.called)
            # Имитируем удержание указания дольше arm_ms.
            service._pointer_arm_since = time.monotonic() - 0.3
            second = service._pointer_update(hand, "point", frame, 1.0)
            self.assertEqual(second, "move")
            self.assertTrue(move_to.called)

    def test_transient_pinch_does_not_grab_until_armed(self):
        service = self._service(arm_ms=250)
        service._grab_begin = lambda x, y: False
        hand = _hand_with_fingers(2)
        hand[8] = _lm(0.70, 0.50)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo"),
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            first = service._pointer_update(hand, "point", frame, 0.0)
            self.assertEqual(first, "")
            self.assertFalse(service._pointer_pinched)
            # Тот же щипок, но удержанный дольше arm_ms, срабатывает.
            service._pointer_pinch_since = time.monotonic() - 0.3
            second = service._pointer_update(hand, "point", frame, 0.0)
            self.assertEqual(second, "pinch")
            self.assertTrue(service._pointer_pinched)

    def test_peace_still_scrolls(self):
        service = self._service(arm_ms=0)
        hand = _hand_with_fingers(2, 3)
        hand[8] = _lm(0.50, 0.40)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        with (
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo"),
            patch("pyautogui.scroll") as scroll,
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            first = service._pointer_update(hand, "peace", frame, 1.0)
            self.assertEqual(first, "scroll")
            hand[8] = _lm(0.50, 0.50)
            second = service._pointer_update(hand, "peace", frame, 1.0)
            self.assertEqual(second, "scroll")
            self.assertTrue(scroll.called)

    def test_tiny_or_unconfident_hand_is_not_usable(self):
        hand = _open_hand()
        self.assertTrue(gestures._hand_is_usable(hand, 0.9))
        tiny = [
            _lm(
                0.5 + (float(point.x) - 0.5) * 0.1,
                0.5 + (float(point.y) - 0.5) * 0.1,
            )
            for point in hand
        ]
        self.assertFalse(gestures._hand_is_usable(tiny, 0.9))
        self.assertFalse(gestures._hand_is_usable(hand, 0.1))


class WindowGrabTests(unittest.TestCase):
    class FakeGui:
        def __init__(self):
            self.moves = []
            self.handle = 222

        def WindowFromPoint(self, point):
            return self.handle

        def GetAncestor(self, handle, flag):
            return handle

        def IsWindowVisible(self, handle):
            return True

        def IsIconic(self, handle):
            return False

        def GetClassName(self, handle):
            return "Chrome_WidgetWin_1"

        def GetWindowText(self, handle):
            return "Browser"

        def GetWindowRect(self, handle):
            return (100, 100, 900, 700)

        def IsWindow(self, handle):
            return handle == self.handle

        def SetWindowPos(self, handle, insert, x, y, width, height, flags):
            self.moves.append((x, y, width, height, flags))

    def test_pinch_grabs_moves_and_releases_window(self):
        gui = self.FakeGui()
        con = SimpleNamespace(GA_ROOT=2, HWND_TOP=0, SWP_NOSIZE=1,
                              SWP_NOACTIVATE=16)
        service = gestures.GestureService()
        service._settings = {
            "profile": "marvel",
            "pointer": {
                "enabled": True,
                "grab_windows": True,
                "smoothing": 0.35,
                "dead_zone": 0.012,
                "click_cooldown_ms": 350,
                "arm_ms": 0,
                "scroll_speed": 3,
                "optical_flow": False,
            },
            "speak_actions": False,
        }
        events = []

        def record_grab(state, title=""):
            events.append(
                (state, title or service._grab_info.get("title", ""))
            )

        service._publish_grab = record_grab
        hand = _hand_with_fingers(2)
        frame = np.zeros((480, 640, 3), dtype=np.uint8)

        with (
            patch.object(
                gestures,
                "_win32_window",
                return_value=(gui, con, SimpleNamespace()),
            ),
            patch("pyautogui.size", return_value=(1920, 1080)),
            patch("pyautogui.moveTo"),
            patch("pyautogui.scroll"),
            patch("pyautogui.click"),
            patch("pyautogui.mouseDown"),
            patch("pyautogui.mouseUp"),
        ):
            first = service._pointer_update(hand, "point", frame, 0.0)
            self.assertEqual(first, "grab")
            self.assertEqual(service._grab_hwnd, 222)
            self.assertEqual(events[0][0], "start")
            self.assertEqual(events[0][1], "Browser")

            hand[8] = _lm(0.62, 0.52)
            second = service._pointer_update(hand, "point", frame, 0.0)
            self.assertEqual(second, "grab")
            self.assertTrue(gui.moves)
            self.assertEqual(gui.moves[-1][2:4], (0, 0))

            third = service._pointer_update(hand, "point", frame, 0.5)
            self.assertEqual(third, "grab_end")
            self.assertEqual(service._grab_hwnd, 0)
            self.assertEqual(events[-1][0], "end")
            self.assertEqual(events[-1][1], "Browser")


class WindowGeometryTests(unittest.TestCase):
    WORK = (0, 0, 1920, 1080)

    def test_snap_bounds(self):
        left = gestures._snap_bounds(self.WORK, "left")
        right = gestures._snap_bounds(self.WORK, "right")
        top = gestures._snap_bounds(self.WORK, "top")
        bottom = gestures._snap_bounds(self.WORK, "bottom")
        self.assertEqual(left, (0, 0, 960, 1080))
        self.assertEqual(right, (960, 0, 960, 1080))
        self.assertEqual(top, (0, 0, 1920, 540))
        self.assertEqual(bottom, (0, 540, 1920, 540))
        self.assertEqual(
            gestures._snap_bounds(self.WORK, "unknown"),
            (0, 0, 1920, 1080),
        )

    def test_resize_bounds_keeps_center(self):
        self.assertEqual(
            gestures._resize_bounds((100, 100, 500, 400), 0.12),
            (76, 82, 448, 336),
        )

    def test_resize_bounds_respects_minimum(self):
        self.assertEqual(
            gestures._resize_bounds((0, 0, 100, 100), -0.5),
            (-110, -70, 320, 240),
        )


class FakeCapture:
    def __init__(self, *args, **kwargs):
        self.released = False
        self.frame = np.zeros((480, 640, 3), dtype=np.uint8)

    def isOpened(self):
        return not self.released

    def set(self, *args):
        return True

    def get(self, prop):
        return 640.0 if prop == 3 else 480.0

    def read(self):
        if self.released:
            return False, None
        return True, self.frame.copy()

    def release(self):
        self.released = True


class CameraServiceTests(unittest.TestCase):
    def test_network_url_masks_credentials(self):
        masked = _mask_url("http://user:secret@10.0.0.5:8080/video")
        self.assertIn("***@10.0.0.5", masked)
        self.assertNotIn("secret", masked)

    def test_capture_produces_jpeg(self):
        service = CameraService()
        with patch("cv2.VideoCapture", FakeCapture):
            service.start(
                {
                    "source": "pc",
                    "index": 0,
                    "stream_fps": 20,
                    "analyze_fps": 20,
                }
            )
            try:
                deadline = time.time() + 3.0
                jpeg = b""
                while time.time() < deadline and not jpeg:
                    time.sleep(0.05)
                    jpeg = service.snapshot_jpeg()
                self.assertGreater(len(jpeg), 0)
                self.assertTrue(service.is_running())
            finally:
                service.stop()
        self.assertFalse(service.is_running())

    def test_network_source_requires_url(self):
        service = CameraService()
        service.start({"source": "network", "url": ""})
        try:
            deadline = time.time() + 2.0
            while time.time() < deadline and not service.status()["error"]:
                time.sleep(0.05)
            self.assertIn("URL", service.status()["error"])
        finally:
            service.stop()

    def test_msmf_is_preferred_on_windows(self):
        names = [name for name, _ in _backend_candidates("auto")]
        if os.name == "nt":
            self.assertEqual(names[0], "msmf")
            self.assertIn("dshow", names)
        else:
            self.assertEqual(names, ["any"])

    def test_quality_preset_updates_stream_settings(self):
        config = {
            "camera": {
                "quality": "quality",
                "stream_fps": 5,
                "jpeg_quality": 40,
            }
        }
        with (
            patch.object(
                gestures.config_module,
                "read_config_file",
                return_value=config,
            ),
            patch(
                "app.performance.detect_tier",
                return_value="standard",
            ),
        ):
            settings = load_camera_settings()
        self.assertEqual(settings["quality"], "quality")
        self.assertEqual(
            settings["stream_fps"],
            QUALITY_PRESETS["quality"]["stream_fps"],
        )
        self.assertEqual(
            settings["jpeg_quality"],
            QUALITY_PRESETS["quality"]["jpeg_quality"],
        )


class GestureRestartTests(unittest.TestCase):
    class FakeLandmarker:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    def test_landmarker_is_reused_after_stop(self):
        created = []

        def create():
            landmarker = self.FakeLandmarker()
            created.append(landmarker)
            return object(), object(), landmarker

        camera = SimpleNamespace(
            is_running=lambda: True,
            subscribe=lambda callback: None,
            unsubscribe=lambda callback: None,
            has_clients=lambda: False,
        )
        service = gestures.GestureService()

        def wait_running():
            deadline = time.time() + 3.0
            while (
                time.time() < deadline
                and (
                    not service.status()["running"]
                    or service._landmarker is None
                )
            ):
                time.sleep(0.02)

        with patch.object(
            gestures, "get_camera_service", return_value=camera
        ), patch.object(service, "_create_landmarker", side_effect=create):
            service.start()
            wait_running()
            first = service._landmarker
            self.assertIsNotNone(first)
            service.stop()
            # Закрытие чужого landmarker роняло detect после рестарта.
            self.assertFalse(first.closed)

            service.start()
            wait_running()
            self.assertIs(service._landmarker, first)
            self.assertEqual(len(created), 1)
            service.stop()


class OverlayGatingTests(unittest.TestCase):
    def test_overlay_is_not_encoded_without_clients(self):
        encoded = []
        camera = SimpleNamespace(
            has_clients=lambda: False,
            encode_jpeg=lambda frame: encoded.append(frame) or b"jpeg",
            publish_overlay=lambda jpeg: None,
        )
        service = SimpleNamespace(
            _camera=camera,
            _last_overlay_at=0.0,
            _error="",
        )

        gestures.GestureService._publish_overlay(
            service, np.zeros((4, 4, 3), dtype=np.uint8)
        )

        self.assertEqual(encoded, [])

    def test_overlay_is_encoded_for_clients(self):
        published = []
        camera = SimpleNamespace(
            has_clients=lambda: True,
            encode_jpeg=lambda frame: b"jpeg",
            publish_overlay=published.append,
        )
        service = SimpleNamespace(
            _camera=camera,
            _last_overlay_at=0.0,
            _error="",
        )

        gestures.GestureService._publish_overlay(
            service, np.zeros((4, 4, 3), dtype=np.uint8)
        )

        self.assertEqual(published, [b"jpeg"])


class TwoHandGestureTests(unittest.TestCase):
    def _shift(self, hand, dx):
        return [_lm(point.x + dx, point.y) for point in hand]

    def test_stop_with_two_still_open_palms(self):
        hand = _open_hand()
        left = self._shift(hand, -0.25)
        right = self._shift(hand, 0.25)
        now = time.monotonic()
        history = [
            (now - 0.4, 0.50),
            (now - 0.3, 0.505),
            (now - 0.2, 0.498),
            (now - 0.1, 0.502),
            (now, 0.50),
        ]
        label = gestures._two_hand_gesture(
            [left, right],
            None,
            {
                "zoom_ratio": 0.12,
                "rotate_degrees": 18,
                "stop_distance": 0.32,
                "stop_still_ratio": 0.05,
            },
            history,
        )
        self.assertEqual(label, "stop")

    def test_confirm_with_two_thumbs_up(self):
        hand = _hand_with_fingers(1)
        left = self._shift(hand, -0.25)
        right = self._shift(hand, 0.25)
        label = gestures._two_hand_gesture(
            [left, right], None, {"zoom_ratio": 0.12, "rotate_degrees": 18}
        )
        self.assertEqual(label, "confirm")

    def test_moving_open_palms_are_not_stop(self):
        hand = _open_hand()
        left = self._shift(hand, -0.25)
        right = self._shift(hand, 0.25)
        now = time.monotonic()
        history = [
            (now - 0.4, 0.30),
            (now - 0.3, 0.36),
            (now - 0.2, 0.42),
            (now - 0.1, 0.48),
            (now, 0.54),
        ]
        label = gestures._two_hand_gesture(
            [left, right],
            None,
            {
                "zoom_ratio": 0.12,
                "rotate_degrees": 18,
                "stop_distance": 0.32,
                "stop_still_ratio": 0.05,
            },
            history,
        )
        self.assertNotEqual(label, "stop")


class HandTrackingTests(unittest.TestCase):
    def _service(self):
        service = gestures.GestureService()
        service._settings = gestures.load_gesture_settings()
        return service

    def test_tracks_follow_position_not_order(self):
        service = self._service()
        hand = _open_hand()
        left = [_lm(point.x - 0.2, point.y) for point in hand]
        right = [_lm(point.x + 0.2, point.y) for point in hand]
        left_meta = [SimpleNamespace(category_name="Left", score=0.9)]
        right_meta = [SimpleNamespace(category_name="Right", score=0.8)]

        first = service._track_hands(
            [left, right], [left_meta, right_meta], mirrored=True
        )
        self.assertEqual([item[0].side for item in first], ["Left", "Right"])
        left_id = first[0][0].track_id
        right_id = first[1][0].track_id

        # Руки поменялись местами в списке — треки должны остаться
        # привязанными к своим позициям.
        second = service._track_hands(
            [right, left], [right_meta, left_meta], mirrored=True
        )
        self.assertEqual(second[0][0].track_id, right_id)
        self.assertEqual(second[1][0].track_id, left_id)

    def test_handedness_is_swapped_for_rear_camera(self):
        meta = [SimpleNamespace(category_name="Left", score=0.9)]
        side, score = gestures.GestureService._handedness_for(
            [meta], 0, mirrored=False
        )
        self.assertEqual(side, "Right")
        self.assertAlmostEqual(score, 0.9)

        side, _ = gestures.GestureService._handedness_for(
            [meta], 0, mirrored=True
        )
        self.assertEqual(side, "Left")

    def test_face_detector_handles_empty_frame(self):
        service = self._service()
        faces = service._detect_faces(
            np.zeros((240, 320, 3), dtype=np.uint8)
        )
        self.assertEqual(faces, [])
        self.assertTrue(service.status()["person_present"] is False)

    def test_side_specific_profile_is_used(self):
        service = self._service()
        service._settings["profiles"]["custom"] = {
            "fist": {"kind": "action", "action": "stop_speaking"}
        }
        service._settings["hand_profiles"] = {
            "left": "custom",
            "right": "",
        }
        left_actions = service._actions_for_side("Left")
        right_actions = service._actions_for_side("Right")
        self.assertIn("fist", left_actions)
        self.assertIs(right_actions, service._active_actions())


class CameraJpegQueueTests(unittest.TestCase):
    def test_wait_for_jpeg_returns_new_frame_once(self):
        service = CameraService()
        service.publish_overlay(b"overlay-1")
        seq, jpeg = service.wait_for_jpeg(0, timeout=0.2, overlay=True)
        self.assertEqual(jpeg, b"overlay-1")
        self.assertGreater(seq, 0)
        seq2, jpeg2 = service.wait_for_jpeg(seq, timeout=0.05, overlay=True)
        self.assertEqual(jpeg2, b"")
        self.assertEqual(seq2, 0)

    def test_latest_jpeg_can_ignore_overlay(self):
        service = CameraService()
        service.publish_overlay(b"overlay")
        with service._jpeg_cond:
            service._raw_jpeg = b"raw"
            service._raw_jpeg_at = time.time()
        self.assertEqual(service.latest_jpeg(), b"overlay")
        self.assertEqual(service.latest_jpeg(prefer_overlay=False), b"raw")


if __name__ == "__main__":
    unittest.main()
