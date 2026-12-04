"""Тесты захвата экрана и вспомогательных функций мини-ассистента."""

import io

from PIL import Image

from app import screen_capture


def _image(width=400, height=300):
    return Image.new("RGB", (width, height), (20, 30, 40))


def test_normalize_rect_keeps_positive_size():
    assert screen_capture.normalize_rect((10, 20, 0, -5)) == (
        10,
        20,
        1,
        1,
    )


def test_normalize_rect_rejects_bad_shape():
    try:
        screen_capture.normalize_rect((1, 2, 3))
    except ValueError:
        return
    raise AssertionError("ожидался ValueError")


def test_image_to_jpeg_limits_side_and_returns_jpeg():
    image = _image(4000, 2000)
    data = screen_capture.image_to_jpeg(image, max_side=800, quality=70)
    assert data.startswith(b"\xff\xd8")
    decoded = Image.open(io.BytesIO(data))
    assert max(decoded.size) <= 800


def test_image_to_jpeg_keeps_small_image():
    image = _image(320, 200)
    data = screen_capture.image_to_jpeg(image, max_side=1600)
    decoded = Image.open(io.BytesIO(data))
    assert decoded.size == (320, 200)


def test_virtual_screen_rect_is_positive():
    left, top, width, height = screen_capture.get_virtual_screen_rect()
    assert isinstance(left, int)
    assert isinstance(top, int)
    assert width > 0
    assert height > 0


def test_capture_region_uses_expected_bbox(monkeypatch):
    calls = []

    def fake_grab(bbox=None):
        calls.append(bbox)
        return _image()

    monkeypatch.setattr(screen_capture.ImageGrab, "grab", fake_grab)
    image = screen_capture.capture_region((10, 20, 30, 40))
    assert image.size == (400, 300)
    assert calls == [(10, 20, 40, 60)]


def test_window_meta_handles_missing_hwnd():
    meta = screen_capture.window_meta(0)
    assert meta["hwnd"] == 0
    assert meta["title"] == ""
    assert meta["process"] == ""


def test_hidden_window_without_hwnd_is_noop():
    with screen_capture.hidden_window(0):
        pass


def test_set_circular_region_does_not_raise_for_zero_hwnd():
    screen_capture.set_circular_region(0, 64)
    screen_capture.clear_window_region(0)
