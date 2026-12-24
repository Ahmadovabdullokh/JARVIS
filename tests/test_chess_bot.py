"""Тесты шахматного агента: распознавание доски, ходы, инструменты."""

import json
import time
from types import SimpleNamespace

import chess
import pytest
from PIL import Image, ImageDraw

from app import chess_bot
from app import config as config_module
from app.pc_agent import hinted_tools_for_query
from app.tools import chess as chess_tools
from app.tools.base import ToolRegistry

LIGHT = (228, 234, 205)
DARK = (118, 150, 86)
CELL = 60


def _render_piece(draw, cx, cy, symbol):
    white = symbol.isupper()
    color = (255, 255, 255) if white else (45, 45, 45)
    outline = (60, 60, 60) if white else (15, 15, 15)
    kind = symbol.upper()
    if kind == "P":
        draw.ellipse(
            (cx - 7, cy - 18, cx + 7, cy - 4),
            fill=color,
            outline=outline,
        )
        draw.polygon(
            [
                (cx - 13, cy + 16),
                (cx + 13, cy + 16),
                (cx + 7, cy),
                (cx - 7, cy),
            ],
            fill=color,
            outline=outline,
        )
    elif kind == "R":
        draw.rectangle(
            (cx - 11, cy - 10, cx + 11, cy + 16),
            fill=color,
            outline=outline,
        )
        draw.rectangle(
            (cx - 14, cy - 18, cx + 14, cy - 8),
            fill=color,
            outline=outline,
        )
    elif kind == "N":
        draw.polygon(
            [
                (cx - 10, cy + 16),
                (cx + 10, cy + 16),
                (cx + 11, cy - 2),
                (cx + 2, cy - 18),
                (cx - 10, cy - 6),
            ],
            fill=color,
            outline=outline,
        )
    elif kind == "B":
        draw.polygon(
            [
                (cx, cy - 18),
                (cx + 11, cy - 2),
                (cx + 12, cy + 16),
                (cx - 12, cy + 16),
                (cx - 11, cy - 2),
            ],
            fill=color,
            outline=outline,
        )
    elif kind == "Q":
        draw.polygon(
            [
                (cx - 14, cy + 16),
                (cx + 14, cy + 16),
                (cx + 11, cy - 6),
                (cx + 4, cy - 18),
                (cx, cy - 8),
                (cx - 4, cy - 18),
                (cx - 11, cy - 6),
            ],
            fill=color,
            outline=outline,
        )
    elif kind == "K":
        draw.rectangle(
            (cx - 10, cy - 4, cx + 10, cy + 16),
            fill=color,
            outline=outline,
        )
        draw.rectangle((cx - 3, cy - 20, cx + 3, cy - 2), fill=color)
        draw.rectangle((cx - 9, cy - 13, cx + 9, cy - 8), fill=color)


def _render_board(board, bottom="white", cell=CELL):
    rows = chess_bot.display_rows_from_placement(
        board.board_fen(), bottom
    )
    size = cell * 8
    image = Image.new("RGB", (size, size), LIGHT)
    draw = ImageDraw.Draw(image)
    for row in range(8):
        for col in range(8):
            x1, y1 = col * cell, row * cell
            fill = LIGHT if (row + col) % 2 == 0 else DARK
            draw.rectangle(
                (x1, y1, x1 + cell - 1, y1 + cell - 1), fill=fill
            )
            # Координатные метки в углах (как на реальной доске).
            label_color = (50, 90, 50) if fill == LIGHT else (230, 240, 210)
            if col == 0:
                draw.rectangle(
                    (x1 + 3, y1 + 4, x1 + 11, y1 + 15),
                    fill=label_color,
                )
            if row == 7:
                draw.rectangle(
                    (x1 + cell - 12, y1 + cell - 14, x1 + cell - 3,
                     y1 + cell - 3),
                    fill=label_color,
                )
            symbol = rows[row][col]
            if symbol != ".":
                _render_piece(
                    draw,
                    x1 + cell // 2,
                    y1 + cell // 2,
                    symbol,
                )
    return image


def _window_with_board(board_image, offset=(100, 100), size=(800, 700)):
    window = Image.new("RGB", size, (24, 28, 30))
    window.paste(board_image, offset)
    return window


class TestChessBoardHelpers:

    def test_rows_and_placement_roundtrip(self):
        rows = chess_bot.rows_from_placement(
            chess_bot.START_PLACEMENT
        )
        assert len(rows) == 8
        assert rows[0] == "rnbqkbnr"
        assert rows[6] == "PPPPPPPP"
        assert chess_bot.placement_from_rows(rows) == (
            chess_bot.START_PLACEMENT
        )
        with pytest.raises(ValueError):
            chess_bot.rows_from_placement("8/8/8")

    def test_flip_rows_rotates_board(self):
        rows = chess_bot.rows_from_placement(
            "4k3/8/8/8/8/8/P7/4K3"
        )
        flipped = chess_bot.flip_rows(rows)
        assert flipped[0] == "...K...."
        assert flipped[7] == "...k...."
        placement = chess_bot.placement_white_from_display(
            flipped, "black"
        )
        assert placement == "4k3/8/8/8/8/8/P7/4K3"

    def test_build_board_and_move_matcher(self):
        board = chess_bot.build_board(
            chess_bot.START_PLACEMENT, "w"
        )
        assert board.turn == chess.WHITE
        assert board.is_valid()
        move = chess_bot._find_move_to_placement(board, "8/8/8/8/8/8/8/8")
        assert move is None
        after = board.copy()
        after.push_san("e4")
        found = chess_bot._find_move_to_placement(
            board, after.board_fen()
        )
        assert found is not None
        assert board.san(found) == "e4"
        with pytest.raises(ValueError):
            chess_bot.build_board("8/8/8/8/8/8/8/8", "w")

    def test_board_bbox_found_on_window_image(self):
        import numpy as np

        board = _render_board(chess.Board())
        window = _window_with_board(board, offset=(40, 30), size=(640, 560))
        rgb = np.array(window)
        bbox = chess_bot.find_board_bbox(rgb)
        assert bbox == (40, 30, 480, 480)
        empty = np.zeros((300, 300, 3), dtype=np.uint8)
        assert chess_bot.find_board_bbox(empty) is None


class TestChessRecognition:

    def test_templates_and_recognition_after_moves(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            chess_bot, "TEMPLATES_FILE", tmp_path / "templates.npz"
        )
        start = chess.Board()
        board_rgb = __import__("numpy").array(_render_board(start))
        rows = chess_bot.rows_from_placement(start.board_fen())
        templates = chess_bot.build_templates(board_rgb, rows)
        assert set(templates) == set(chess_bot.TEMPLATE_TYPES)
        assert chess_bot.save_templates(templates) is True
        loaded = chess_bot.load_templates()
        assert loaded is not None
        assert set(loaded) == set(chess_bot.TEMPLATE_TYPES)

        recognized, score = chess_bot.recognize_board(
            board_rgb, loaded
        )
        assert recognized == rows
        assert score > 0.7

        # Позиция после нескольких ходов (фигуры на других клетках и
        # на клетках другого цвета) рисуется заново теми же фигурами.
        game = chess.Board()
        for san in ("e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "d4", "exd4"):
            game.push_san(san)
        rgb2 = __import__("numpy").array(_render_board(game))
        recognized2, score2 = chess_bot.recognize_board(rgb2, loaded)
        assert chess_bot.placement_from_rows(recognized2) == (
            game.board_fen()
        )
        assert score2 > 0.7

    def test_recognition_for_black_bottom(self, tmp_path, monkeypatch):
        import numpy as np

        monkeypatch.setattr(
            chess_bot, "TEMPLATES_FILE", tmp_path / "templates.npz"
        )
        start = chess.Board()
        white_rgb = np.array(_render_board(start, bottom="white"))
        rows_white = chess_bot.rows_from_placement(start.board_fen())
        templates = chess_bot.build_templates(white_rgb, rows_white)

        game = chess.Board()
        game.push_san("e4")
        game.push_san("e5")
        black_view = _render_board(game, bottom="black")
        recognized, _score = chess_bot.recognize_board(
            np.array(black_view), templates
        )
        placement = chess_bot.placement_white_from_display(
            recognized, "black"
        )
        assert placement == game.board_fen()

    def test_vision_state_parsing_with_fences(self, monkeypatch):
        display_rows = [
            "....k...",
            "........",
            "........",
            "........",
            "........",
            "........",
            "P.......",
            "....K...",
        ]
        payload = {
            "placement": chess_bot.placement_from_rows(display_rows),
            "bottom": "white",
            "side_to_move": "black",
            "confidence": 0.9,
        }
        monkeypatch.setattr(
            chess_bot,
            "_vision_raw",
            lambda *args, **kwargs: "```json\n"
            + json.dumps(payload)
            + "\n```",
        )
        state = chess_bot.vision_board_state(object())
        assert state["bottom"] == "white"
        assert state["side_to_move"] == "black"
        placement = chess_bot._placement_from_vision_state(state)
        assert placement == "4k3/8/8/8/8/8/P7/4K3"

    def test_vision_state_black_bottom_is_flipped(self):
        white_placement = "4k3/8/8/8/8/8/P7/4K3"
        white_rows = chess_bot.rows_from_placement(white_placement)
        display = chess_bot.flip_rows(white_rows)
        state = {
            "rows": display,
            "bottom": "black",
            "side_to_move": "unknown",
            "confidence": 0.8,
            "raw": "",
        }
        placement = chess_bot._placement_from_vision_state(state)
        assert placement == white_placement

    def test_parse_json_object_rejects_garbage(self):
        with pytest.raises(ValueError):
            chess_bot._parse_json_object("нет json")


class _FakePyAutoGui:
    def __init__(self):
        self.moves = []
        self.clicks = 0
        self.downs = 0
        self.ups = 0
        self.pressed = []

    def moveTo(self, x, y, duration=0.0):
        self.moves.append((x, y))

    def click(self):
        self.clicks += 1

    def mouseDown(self):
        self.downs += 1

    def mouseUp(self):
        self.ups += 1

    def press(self, key):
        self.pressed.append(key)


class _FakeEngine:
    def __init__(self, move):
        self.move = move
        self.closed = False

    def best_move(self, board, move_time=1.0):
        return self.move

    def close(self):
        self.closed = True


def _session_for_tests():
    session = chess_bot.ChessSession(move_time=0.2)
    session.board = chess.Board()
    session.bottom = "white"
    session.user_color = "white"
    session.hwnd = 1
    session.window_title = "Chess Test"
    session.templates = {}
    session.geometry = chess_bot.BoardGeometry(
        img_left=0,
        img_top=0,
        width=800,
        height=800,
        window_left=100,
        window_top=50,
    )
    session._pyautogui = _FakePyAutoGui()
    return session


class TestChessSession:

    def test_make_our_move_clicks_squares_and_updates_board(
        self, monkeypatch
    ):
        session = _session_for_tests()
        move = chess.Move.from_uci("e2e4")
        session._ensure_engine = lambda: _FakeEngine(move)
        monkeypatch.setattr(
            chess_bot, "_force_foreground", lambda hwnd: True
        )
        monkeypatch.setattr(
            session, "_update_geometry_from_capture", lambda: None
        )
        expected_board = session.board.copy()
        expected_board.push(move)
        expected_placement = expected_board.board_fen()

        def fake_recognize():
            clicks = session._pyautogui.clicks
            placement = (
                expected_placement
                if clicks >= 2
                else session.board.board_fen()
            )
            return placement, [], 1.0, None

        monkeypatch.setattr(session, "_recognize_now", fake_recognize)
        san, uci = session.make_our_move()
        assert san == "e4"
        assert uci == "e2e4"
        assert session._pyautogui.moves == [(550, 700), (550, 500)]
        assert session._pyautogui.clicks == 2
        assert session.board.turn == chess.BLACK
        assert session.board.board_fen() == expected_placement

    def test_make_our_move_detects_fast_opponent_reply(self, monkeypatch):
        session = _session_for_tests()
        move = chess.Move.from_uci("e2e4")
        session._ensure_engine = lambda: _FakeEngine(move)
        monkeypatch.setattr(
            chess_bot, "_force_foreground", lambda hwnd: True
        )
        monkeypatch.setattr(
            session, "_update_geometry_from_capture", lambda: None
        )
        after_ours = session.board.copy()
        after_ours.push(move)
        after_reply = after_ours.copy()
        after_reply.push_san("e5")
        reply_placement = after_reply.board_fen()

        def fake_recognize():
            if session._pyautogui.clicks >= 2:
                return reply_placement, [], 1.0, None
            return session.board.board_fen(), [], 1.0, None

        monkeypatch.setattr(session, "_recognize_now", fake_recognize)
        san, uci = session.make_our_move()
        assert san == "e4"
        assert uci == "e2e4"
        assert session._last_opponent_san == "e5"
        assert session.board.board_fen() == reply_placement
        assert session.board.turn == chess.WHITE

    def test_background_loop_plays_multiple_moves(self, monkeypatch):
        session = chess_bot.ChessSession(move_time=0.2)
        session.board = chess.Board()
        session.bottom = "white"
        session.user_color = "white"
        session.max_moves = 2
        session.opponent_timeout = 5.0
        session.window_title = "Chess Test"
        our_moves = ["e4", "Nf3"]
        their_moves = ["e5", "Nc6"]
        played = []
        monkeypatch.setattr(chess_bot, "_notify", lambda *a, **k: None)

        def fake_make_our_move():
            san = our_moves[len(played)]
            played.append(san)
            move = session.board.parse_san(san)
            session.board.push(move)
            session._last_opponent_san = ""
            return san, move.uci()

        def fake_wait_opponent(timeout=None):
            if not their_moves:
                return None
            san = their_moves.pop(0)
            session.board.push_san(san)
            return san

        monkeypatch.setattr(session, "make_our_move", fake_make_our_move)
        monkeypatch.setattr(
            session, "wait_for_opponent", fake_wait_opponent
        )
        session.start()
        deadline = time.monotonic() + 5.0
        while session.is_running() and time.monotonic() < deadline:
            time.sleep(0.05)
        session._thread.join(timeout=1.0)
        assert session.status == "stopped"
        assert session.moves_played == 2
        assert played == ["e4", "Nf3"]
        assert [m[1] for m in session.moves] == [
            "e4", "e5", "Nf3", "Nc6"
        ]

    def test_wait_for_opponent_updates_board(self, monkeypatch):
        session = _session_for_tests()
        session.board.push_san("e4")
        session.poll_interval = 0.3
        game = session.board.copy()
        game.push_san("e5")
        monkeypatch.setattr(
            session,
            "_recognize_now",
            lambda: (game.board_fen(), [], 1.0, None),
        )
        san = session.wait_for_opponent(timeout=2.0)
        assert san == "e5"
        assert session.board.turn == chess.WHITE
        assert session.board.board_fen() == game.board_fen()

    def test_prepare_calibrates_on_window_image(self, monkeypatch, tmp_path):
        import win32gui

        monkeypatch.setattr(
            chess_bot, "TEMPLATES_FILE", tmp_path / "templates.npz"
        )
        board_image = _render_board(chess.Board())
        window = _window_with_board(board_image)
        monkeypatch.setattr(
            chess_bot,
            "find_chess_window",
            lambda hint="": (123, "Chess Test - Chrome", (13, 13, 813, 713)),
        )
        monkeypatch.setattr(
            chess_bot, "_capture_window_rgb", lambda hwnd: window
        )
        monkeypatch.setattr(
            win32gui, "GetWindowRect", lambda hwnd: (13, 13, 813, 713)
        )
        monkeypatch.setattr(
            chess_bot,
            "vision_board_state",
            lambda image: {
                "rows": chess_bot.rows_from_placement(
                    chess_bot.START_PLACEMENT
                ),
                "bottom": "white",
                "side_to_move": "white",
                "confidence": 1.0,
                "raw": "",
            },
        )
        monkeypatch.setattr(
            "app.proxy.refresh", lambda: False
        )
        session = chess_bot.ChessSession(move_time=0.2)
        session.prepare()
        assert session.window_title == "Chess Test - Chrome"
        assert session.geometry.img_left == 100
        assert session.geometry.width == 480
        assert session.geometry.window_left == 13
        assert session.bottom == "white"
        assert session.user_color == "white"
        assert session.board.fen().startswith(
            chess_bot.START_PLACEMENT + " w"
        )
        assert chess_bot.TEMPLATES_FILE.exists()

        # Распознавание изменившейся позиции на том же окне.
        game = session.board.copy()
        game.push_san("e4")
        moved_window = _window_with_board(_render_board(game))
        monkeypatch.setattr(
            chess_bot, "_capture_window_rgb", lambda hwnd: moved_window
        )
        placement, _rows, score, _img = session._recognize_now()
        assert placement == game.board_fen()
        assert score > 0.7
        session.close()


class TestChessConfigAndTools:

    def test_config_defaults(self):
        chess_cfg = config_module.get_chess_config({})
        assert chess_cfg["engine_path"] == ""
        assert chess_cfg["move_time"] == 1.0
        assert chess_cfg["skill_level"] is None
        cfg = config_module.get_chess_config(
            {
                "chess": {
                    "engine_path": "C:/sf.exe",
                    "move_time": 2,
                    "skill_level": 7,
                }
            }
        )
        assert cfg["engine_path"] == "C:/sf.exe"
        assert cfg["move_time"] == 2.0
        assert cfg["skill_level"] == 7

    def test_tools_registered_and_status_idle(self):
        registry = ToolRegistry()
        chess_tools.register(registry)
        names = {spec.name for spec in registry.all()}
        assert {"chess_start", "chess_move", "chess_stop", "chess_status"} <= names
        assert "не играет" in registry.execute("chess_status", {})
        assert "не играет" in registry.execute("chess_stop", {})

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("Сыграй за меня в шахматы", "start"),
            ("Играй за меня в шахматы", "start"),
            ("сыграй в шахматы", "start"),
            ("давай сыграем партию в шахматы", "start"),
            ("сыграй за меня", "start"),
            ("Стоп шахматы", "stop"),
            ("Останови шахматного агента", "stop"),
            ("Статус шахмат", "status"),
            ("Как там партия в шахматы?", "status"),
            ("Сделай ход в шахматах", "move"),
            ("шахматы сделай ход", "move"),
            ("Расскажи анекдот", None),
            ("Открой браузер", None),
        ],
    )
    def test_direct_chess_commands(self, monkeypatch, text, expected):
        monkeypatch.setattr(chess_bot, "_SESSION", None)
        assert chess_bot.detect_command(text) == expected

    def test_direct_commands_with_active_session(self, monkeypatch):
        monkeypatch.setattr(chess_bot, "_SESSION", object())
        assert chess_bot.detect_command("сделай ход") == "move"
        assert chess_bot.detect_command("стоп") == "stop"
        assert chess_bot.detect_command("запусти занова") == "start"
        assert chess_bot.detect_command("продолжай") == "start"

    def test_agent_hints_include_chess(self):
        hints = hinted_tools_for_query("сыграй в шахматы за меня")
        assert "chess_start" in hints
        assert "chess_move" in hints
        assert "chess_stop" in hints
        hints_code = hinted_tools_for_query("chess")
        assert "chess_start" in hints_code

    def test_llm_fallback_move(self, monkeypatch):
        fake_llm = SimpleNamespace(
            use_llm=True,
            ask=lambda *args, **kwargs: "лучший ход: e2e4",
        )
        import app.main as assistant_main

        monkeypatch.setattr(assistant_main, "get_llm", lambda: fake_llm)
        board = chess.Board()
        move = chess_bot._llm_best_move(board)
        assert move == chess.Move.from_uci("e2e4")

        bad_llm = SimpleNamespace(
            use_llm=True,
            ask=lambda *args, **kwargs: "e2e5",
        )
        monkeypatch.setattr(assistant_main, "get_llm", lambda: bad_llm)
        with pytest.raises(RuntimeError):
            chess_bot._llm_best_move(board)

    def test_find_engine_path_explicit(self, tmp_path, monkeypatch):
        exe = tmp_path / "stockfish-test.exe"
        exe.write_bytes(b"stub")
        monkeypatch.setattr(
            chess_bot,
            "_read_config",
            lambda: {"chess": {"engine_path": str(exe)}},
        )
        assert chess_bot.find_engine_path() == str(exe)
