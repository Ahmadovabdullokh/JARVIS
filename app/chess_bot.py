"""Шахматный агент, играющий по экрану.

Модуль делает три вещи:

1. Находит окно с шахматной партией и доску на его снимке (PrintWindow),
   распознаёт позицию по шаблонам фигур (резервно — Groq Vision).
2. Считает лучший ход через Stockfish (если движок не найден — просит
   ход у активной LLM).
3. Выполняет ход мышью (клик-клик или перетаскивание) и проверяет, что
   позиция на доске изменилась; в фоне ждёт ход соперника и продолжает
   партию.

Публичные точки входа для инструментов: ``start_session``,
``stop_session``, ``session_status``, ``move_once``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.logging import get_logger
from app.paths import BASE_DIR, DATA_DIR

log = get_logger(__name__)

START_PLACEMENT = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"
TEMPLATE_TYPES = ("P", "N", "B", "R", "Q", "K")
TEMPLATE_VERSION = 1
FEATURE_SIZE = 24
EMPTY_RATIO = 0.055
TEMPLATES_FILE = DATA_DIR / "chess" / "templates.npz"

_COLOR_RU = {"white": "белых", "black": "чёрных"}


# ============================================================
# ДОСКА, ШАБЛОНЫ И РАСПОЗНАВАНИЕ
# ============================================================


@dataclass
class BoardGeometry:
    """Положение доски: смещение в снимке окна и экранные координаты."""

    img_left: int
    img_top: int
    width: int
    height: int
    window_left: int
    window_top: int

    def screen_point(self, row, col):
        x = (
            self.window_left
            + self.img_left
            + (col + 0.5) * self.width / 8.0
        )
        y = (
            self.window_top
            + self.img_top
            + (row + 0.5) * self.height / 8.0
        )
        return int(round(x)), int(round(y))


def rows_from_placement(placement):
    """FEN-расстановка -> 8 строк по 8 символов ('.' — пусто)."""

    rows = []
    for line in str(placement or "").strip().split("/"):
        row = ""
        for char in line:
            if char.isdigit():
                row += "." * int(char)
            else:
                row += char
        if len(row) != 8:
            raise ValueError(f"Некорректная строка FEN: {line!r}")
        rows.append(row)
    if len(rows) != 8:
        raise ValueError("В FEN должно быть 8 рядов фигур.")
    return rows


def placement_from_rows(rows):
    """8 строк по 8 символов -> FEN-расстановка."""

    if len(rows) != 8 or any(len(row) != 8 for row in rows):
        raise ValueError("Ожидалось поле 8x8.")
    lines = []
    for row in rows:
        line = ""
        empty = 0
        for char in row:
            if char == ".":
                empty += 1
                continue
            if empty:
                line += str(empty)
                empty = 0
            line += char
        if empty:
            line += str(empty)
        lines.append(line)
    return "/".join(lines)


def flip_rows(rows):
    """Поворот доски на 180 градусов (вид со стороны чёрных)."""

    return [row[::-1] for row in reversed(rows)]


def placement_white_from_display(display_rows, bottom):
    """Расстановка FEN (вид со стороны белых) из строк как на экране."""

    if str(bottom).lower() == "black":
        display_rows = flip_rows(display_rows)
    return placement_from_rows(display_rows)


def display_rows_from_placement(placement, bottom):
    rows = rows_from_placement(placement)
    if str(bottom).lower() == "black":
        rows = flip_rows(rows)
    return rows


def _color_letter(color):
    return "w" if str(color).lower().startswith("w") else "b"


def _turn_letter(value):
    text = str(value or "").strip().lower()
    if text.startswith("w"):
        return "w"
    if text.startswith("b"):
        return "b"
    return "w"


def _is_user_turn(board, user_color):
    """True, если сейчас ход пользователя (chess.Board.turn — bool)."""

    return bool(board.turn) == (_color_letter(user_color) == "w")


def _placement_is_valid(placement):
    for turn in ("w", "b"):
        try:
            build_board(placement, turn)
            return True
        except ValueError:
            continue
    return False


def build_board(placement, turn="w"):
    """Создаёт python-chess Board по расстановке и очереди хода."""

    import chess

    rows = rows_from_placement(placement)

    def has(square, piece):
        row = 8 - int(square[1])
        col = ord(square[0]) - ord("a")
        return rows[row][col] == piece

    castling = ""
    if has("e1", "K"):
        if has("h1", "R"):
            castling += "K"
        if has("a1", "R"):
            castling += "Q"
    if has("e8", "k"):
        if has("h8", "r"):
            castling += "k"
        if has("a8", "r"):
            castling += "q"
    fen = f"{placement} {turn} {castling or '-'} - 0 1"
    board = chess.Board(fen)
    if not board.is_valid():
        raise ValueError("Позиция на доске некорректна.")
    return board


def find_board_bbox(rgb):
    """Ищет доску на снимке (RGB-массив numpy). Возвращает (x, y, w, h)."""

    import cv2
    import numpy as np

    if rgb is None or getattr(rgb, "size", 0) == 0:
        return None
    r = rgb[:, :, 0].astype(np.int32)
    g = rgb[:, :, 1].astype(np.int32)
    b = rgb[:, :, 2].astype(np.int32)
    green = (g > r + 15) & (g > b + 25) & (g > 90) & (r < 180)
    cream = (
        (r > 190) & (g > 190) & (b > 160) & (np.abs(r - g) < 40)
    )
    mask = (green | cream).astype(np.uint8) * 255
    mask = cv2.morphologyEx(
        mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)
    )
    num, _labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    best = None
    for index in range(1, num):
        x, y, w, h, area = stats[index]
        if w < 160 or h < 160:
            continue
        if not 0.8 <= float(w) / float(h) <= 1.25:
            continue
        candidate = (int(area), int(x), int(y), int(w), int(h))
        if best is None or candidate[0] > best[0]:
            best = candidate
    if best is None:
        return None
    return best[1], best[2], best[3], best[4]


def _cell_box(height, width, row, col):
    x1 = int(round(col * width / 8.0))
    x2 = int(round((col + 1) * width / 8.0))
    y1 = int(round(row * height / 8.0))
    y2 = int(round((row + 1) * height / 8.0))
    return y1, y2, x1, x2


def _get_cell(board_rgb, row, col):
    height, width = board_rgb.shape[:2]
    y1, y2, x1, x2 = _cell_box(height, width, row, col)
    return board_rgb[y1:y2, x1:x2]


def _bg_color(cell):
    import numpy as np

    n = 5
    h, w = cell.shape[:2]
    patches = [
        cell[3:3 + n, 3:3 + n],
        cell[3:3 + n, w - 3 - n:w - 3],
        cell[h - 3 - n:h - 3, 3:3 + n],
        cell[h - 3 - n:h - 3, w - 3 - n:w - 3],
    ]
    pixels = np.concatenate(
        [patch.reshape(-1, 3) for patch in patches], axis=0
    )
    return np.median(pixels, axis=0)


def _foreground_mask(cell, threshold=38, inner=0.05):
    import numpy as np

    height, width = cell.shape[:2]
    background = _bg_color(cell).astype(float)
    diff = np.sqrt(
        ((cell.astype(float) - background) ** 2).sum(axis=2)
    )
    mask = diff > threshold
    mh, mw = int(height * inner), int(width * inner)
    mask[:mh, :] = False
    mask[height - mh:, :] = False
    mask[:, :mw] = False
    mask[:, width - mw:] = False
    # Координатные метки: цифры слева сверху, буквы справа снизу.
    mask[: int(height * 0.30), : int(width * 0.24)] = False
    mask[int(height * 0.80):, int(width * 0.86):] = False
    return mask


def _cell_features(cell):
    import cv2
    import numpy as np

    mask = _foreground_mask(cell)
    ys, xs = np.where(mask)
    if ys.size == 0:
        return np.zeros((FEATURE_SIZE, FEATURE_SIZE), np.float32), 0.0, 0.0
    y1, y2 = int(ys.min()), int(ys.max()) + 1
    x1, x2 = int(xs.min()), int(xs.max()) + 1
    crop = mask[y1:y2, x1:x2].astype(np.float32)
    crop = cv2.resize(
        crop, (FEATURE_SIZE, FEATURE_SIZE), interpolation=cv2.INTER_AREA
    )
    brightness = float(cell[mask].astype(float).mean())
    return crop, brightness, float(mask.mean())


def build_templates(board_rgb, display_rows):
    """Строит усреднённые шаблоны фигур по известной расстановке."""

    import numpy as np

    collected = {piece: [] for piece in TEMPLATE_TYPES}
    for row in range(8):
        for col in range(8):
            symbol = display_rows[row][col]
            if symbol == ".":
                continue
            piece = symbol.upper()
            if piece not in collected:
                continue
            crop, _bright, _ratio = _cell_features(
                _get_cell(board_rgb, row, col)
            )
            if float(crop.max()) <= 0.0:
                continue
            collected[piece].append(crop)
    templates = {}
    for piece, items in collected.items():
        if items:
            templates[piece] = np.mean(items, axis=0).astype(np.float32)
    return templates


def load_templates():
    try:
        import numpy as np

        if not TEMPLATES_FILE.exists():
            return None
        data = np.load(str(TEMPLATES_FILE), allow_pickle=False)
        version = int(data["version"]) if "version" in data else 0
        if version != TEMPLATE_VERSION:
            return None
        templates = {}
        for piece in TEMPLATE_TYPES:
            if piece not in data:
                return None
            array = np.asarray(data[piece], dtype=np.float32)
            if array.shape != (FEATURE_SIZE, FEATURE_SIZE):
                return None
            templates[piece] = array
        return templates
    except Exception as error:
        log.info(f"[CHESS] Не удалось загрузить шаблоны: {error}")
        return None


def save_templates(templates):
    try:
        import numpy as np

        if not all(piece in templates for piece in TEMPLATE_TYPES):
            return False
        TEMPLATES_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": np.array(TEMPLATE_VERSION, dtype=np.int32)
        }
        for piece in TEMPLATE_TYPES:
            payload[piece] = np.asarray(
                templates[piece], dtype=np.float32
            )
        np.savez_compressed(str(TEMPLATES_FILE), **payload)
        return True
    except Exception as error:
        log.info(f"[CHESS] Не удалось сохранить шаблоны: {error}")
        return False


def recognize_board(board_rgb, templates, empty_ratio=EMPTY_RATIO):
    """Распознаёт 8x8 клеток. Возвращает (rows, min_confidence)."""

    import numpy as np

    if not templates:
        raise ValueError("Шаблоны фигур не загружены.")
    flat_templates = {
        piece: (array.flatten(), float(np.linalg.norm(array)))
        for piece, array in templates.items()
    }
    rows = []
    scores = []
    for row in range(8):
        line = ""
        for col in range(8):
            cell = _get_cell(board_rgb, row, col)
            crop, brightness, ratio = _cell_features(cell)
            if ratio < empty_ratio:
                line += "."
                continue
            vector = crop.flatten()
            norm = float(np.linalg.norm(vector)) + 1e-9
            best_piece = None
            best_score = -1.0
            for piece, (template_vec, template_norm) in (
                flat_templates.items()
            ):
                score = float(
                    np.dot(vector, template_vec)
                    / (norm * template_norm + 1e-9)
                )
                if score > best_score:
                    best_score = score
                    best_piece = piece
            scores.append(best_score)
            white = brightness > 130.0
            line += best_piece if white else best_piece.lower()
        rows.append(line)
    return rows, (min(scores) if scores else 1.0)


def _find_move_to_placement(board, target_placement):
    """Ищет легальный ход, ведущий к указанной расстановке фигур."""

    for move in board.legal_moves:
        candidate = board.copy()
        candidate.push(move)
        if candidate.board_fen() == target_placement:
            return move
    return None


# ============================================================
# ЗРЕНИЕ (GROQ VISION) — РЕЗЕРВ И НАЧАЛЬНАЯ КАЛИБРОВКА
# ============================================================


def _read_config():
    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env", override=False)
    except Exception:
        pass
    try:
        from app import config as config_module

        return config_module.read_config_file() or {}
    except Exception:
        return {}


def _parse_json_object(text):
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Ответ модели не содержит JSON.")
    return json.loads(raw[start:end + 1])


def _vision_raw(image, prompt, max_tokens=500):
    """Отправляет снимок в Groq Vision и возвращает текст ответа."""

    import requests

    from app import config as config_module
    from app import proxy, screen_capture

    try:
        proxy.refresh()
    except Exception:
        pass
    config = _read_config()
    groq = config_module.get_groq_config(config)
    api_key = str(groq.get("api_key") or "").strip()
    model = str(groq.get("vision_model") or "").strip()
    if not api_key or not model:
        raise RuntimeError(
            "Не задан GROQ_API_KEY для зрения — укажите ключ в .env."
        )
    jpeg = screen_capture.image_to_jpeg(image, max_side=1400, quality=85)
    encoded = base64.b64encode(jpeg).decode("ascii")
    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": (
                                    "data:image/jpeg;base64," + encoded
                                ),
                            },
                        },
                    ],
                }
            ],
            "temperature": 0.0,
            "max_completion_tokens": max(200, int(max_tokens)),
            "stream": False,
        },
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") or []
    if not choices:
        error = data.get("error")
        raise RuntimeError(f"Groq Vision вернул пустой ответ: {error}")
    message = choices[0].get("message", {})
    return str(message.get("content") or "").strip()


def vision_board_state(window_image):
    """Просит Groq Vision определить позицию, ориентацию и чей ход."""

    prompt = (
        "Это окно с шахматной партией. Определи позицию на доске и интерфейс. "
        "Верни строго JSON без пояснений: "
        '{"placement": "8 рядов через /, цифры для пустых клеток", '
        '"bottom": "white"|"black", '
        '"side_to_move": "white"|"black"|"unknown", '
        '"confidence": 0..1}. '
        "placement — расположение фигур ровно как на экране: верхняя строка — "
        "верхний ряд доски на экране, слева направо как на экране; используй "
        "KQRBNP для белых и kqrbnp для чёрных. bottom — какие фигуры внизу "
        "экрана. side_to_move — чей сейчас ход (ищи подсказку «Ваш ход», "
        "«Ход соперника» или активные часы)."
    )
    content = _vision_raw(window_image, prompt, max_tokens=500)
    state = _parse_json_object(content)
    placement_raw = str(state.get("placement") or "").strip()
    rows = rows_from_placement(placement_raw)
    bottom = str(state.get("bottom") or "white").strip().lower()
    if bottom not in ("white", "black"):
        bottom = "white"
    side = str(state.get("side_to_move") or "").strip().lower()
    if side not in ("white", "black"):
        side = "unknown"
    try:
        confidence = float(state.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    return {
        "rows": rows,
        "bottom": bottom,
        "side_to_move": side,
        "confidence": confidence,
        "raw": content,
    }


def _placement_from_vision_state(state):
    candidates = []
    rows = state["rows"]
    bottom = state["bottom"]
    # Вариант 1: модель вернула строки как на экране.
    try:
        candidates.append(placement_white_from_display(rows, bottom))
    except ValueError:
        pass
    # Вариант 2: модель вернула FEN со стороны белых.
    try:
        candidates.append(placement_from_rows(rows))
    except ValueError:
        pass
    for placement in candidates:
        if _placement_is_valid(placement):
            return placement
    raise RuntimeError(
        "Vision вернул некорректную шахматную позицию: "
        + str(state.get("raw") or "")[:200]
    )


def vision_placement_from_window(window_image):
    """Надёжно определяет позицию (FEN со стороны белых) через Vision."""

    return _placement_from_vision_state(vision_board_state(window_image))


# ============================================================
# STOCKFISH / ВЫБОР ХОДА
# ============================================================


def find_engine_path(config=None):
    cfg = config if isinstance(config, dict) else _read_config()
    chess_cfg = cfg.get("chess") if isinstance(cfg.get("chess"), dict) else {}
    candidates = []
    explicit = str(
        chess_cfg.get("engine_path")
        or os.getenv("JARVIS_STOCKFISH_PATH")
        or ""
    ).strip()
    if explicit:
        candidates.append(Path(explicit))
    for root in (
        DATA_DIR / "engines",
        BASE_DIR / "data" / "engines",
        BASE_DIR / "tools",
        Path.home() / ".jarvis" / "engines",
    ):
        try:
            if root.exists():
                candidates.extend(sorted(root.rglob("stockfish*.exe")))
        except OSError:
            continue
    which = shutil.which("stockfish")
    if which:
        candidates.append(Path(which))
    for path in candidates:
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return ""


class _StockfishEngine:
    def __init__(self, path, skill_level=None):
        import chess.engine

        self._engine = chess.engine.SimpleEngine.popen_uci(path)
        options = {}
        if skill_level is not None:
            try:
                options["Skill Level"] = max(
                    0, min(20, int(skill_level))
                )
            except (TypeError, ValueError):
                pass
        options["Hash"] = 64
        try:
            self._engine.configure(options)
        except Exception:
            pass

    def best_move(self, board, move_time=1.0):
        import chess.engine

        info = self._engine.analyse(
            board, chess.engine.Limit(time=max(0.1, float(move_time)))
        )
        pv = info.get("pv") or []
        if not pv:
            return None
        move = pv[0]
        return move if move in board.legal_moves else None

    def close(self):
        try:
            self._engine.quit()
        except Exception:
            try:
                self._engine.close()
            except Exception:
                pass


def _llm_best_move(board):
    """Запасной вариант, если Stockfish не установлен."""

    try:
        from app.main import get_llm
    except Exception:
        get_llm = None
    llm = get_llm() if callable(get_llm) else None
    if llm is None or not getattr(llm, "use_llm", False):
        raise RuntimeError(
            "Stockfish не найден. Установите движок скриптом "
            "scripts\\install_stockfish.ps1 или укажите chess.engine_path."
        )
    legal = list(board.legal_moves)
    moves_text = ", ".join(board.uci(move) for move in legal[:80])
    side = "белые" if board.turn else "чёрные"
    prompt = (
        "Ты сильный шахматист. Позиция (FEN): "
        f"{board.fen()}\nХодят {side}. Легальные ходы (UCI): {moves_text}.\n"
        "Выбери сильнейший ход и ответь ТОЛЬКО им в UCI "
        "(например e2e4), без пояснений."
    )
    answer = str(
        llm.ask(
            prompt,
            system="Отвечай только ходом в UCI, без текста вокруг.",
            remember=False,
        )
        or ""
    )
    match = re.search(r"\b([a-h][1-8][a-h][1-8][qrbn]?)\b", answer.lower())
    if not match:
        raise RuntimeError("LLM не вернула ход в UCI.")
    try:
        move = board.parse_uci(match.group(1))
    except Exception as error:
        raise RuntimeError(f"LLM предложила нелегальный ход: {answer[:80]}") from error
    if move not in board.legal_moves:
        raise RuntimeError(f"LLM предложила нелегальный ход: {move}")
    return move


# ============================================================
# ОКНО, МЫШЬ, ВВОД
# ============================================================


def _ensure_windows_ready():
    try:
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    import pyautogui

    return pyautogui


def find_chess_window(title_substring=""):
    """Возвращает (hwnd, title, rect) окна с шахматной партией."""

    _ensure_windows_ready()
    import win32gui

    needle = str(title_substring or "").strip().lower()
    auto_keys = ("шахмат", "chess", "lichess", "chess.com")
    found = []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        low = title.lower()
        if needle:
            if needle not in low:
                return
        elif not any(key in low for key in auto_keys):
            return
        try:
            rect = win32gui.GetWindowRect(hwnd)
        except Exception:
            return
        left, top, right, bottom = rect
        width, height = right - left, bottom - top
        if width < 300 or height < 300:
            return
        found.append((-(width * height), hwnd, title, (left, top, right, bottom)))

    win32gui.EnumWindows(callback, None)
    if not found:
        raise RuntimeError(
            "Не нашёл окно с шахматной партией. Откройте игру в браузере "
            "или укажите window_title (часть заголовка окна)."
        )
    found.sort()
    _, hwnd, title, rect = found[0]
    return hwnd, title, rect


def _force_foreground(hwnd):
    import ctypes

    import win32con
    import win32gui

    if win32gui.GetForegroundWindow() == hwnd:
        return True
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    except Exception:
        pass
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        finally:
            ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == hwnd


def _capture_window_rgb(hwnd):
    from app import screen_capture

    _ensure_windows_ready()
    image = screen_capture.capture_window(hwnd)
    if image is None:
        raise RuntimeError("Не удалось получить снимок окна.")
    return image.convert("RGB")


def _notify(message, speak=False):
    log.info(f"[CHESS] {message}")
    if speak:
        try:
            from app.main import get_agent

            agent = get_agent()
            if agent is not None and callable(
                getattr(agent, "announcer", None)
            ):
                agent._announce(message)
                return
        except Exception:
            pass
    try:
        from app.main import publish_ui_event

        publish_ui_event("assistant", message)
    except Exception:
        pass


# ============================================================
# СЕССИЯ
# ============================================================


class ChessSession:
    def __init__(
        self,
        window_title="",
        play_as="auto",
        move_time=None,
        max_moves=0,
        skill_level=None,
        poll_interval=1.0,
        opponent_timeout=180.0,
    ):
        config = _read_config()
        chess_cfg = (
            config.get("chess")
            if isinstance(config.get("chess"), dict)
            else {}
        )
        if move_time is None:
            try:
                move_time = float(chess_cfg.get("move_time", 1.0))
            except (TypeError, ValueError):
                move_time = 1.0
        if skill_level is None:
            raw_skill = chess_cfg.get("skill_level")
            if raw_skill not in (None, ""):
                try:
                    skill_level = int(raw_skill)
                except (TypeError, ValueError):
                    skill_level = None
        try:
            opponent_timeout = float(
                chess_cfg.get("opponent_timeout", opponent_timeout)
            )
        except (TypeError, ValueError):
            pass
        self.config = config
        self.window_title_hint = str(window_title or "").strip()
        self.play_as = str(play_as or "auto").strip().lower()
        if self.play_as not in ("auto", "white", "black"):
            self.play_as = "auto"
        self.move_time = max(0.1, float(move_time or 1.0))
        self.max_moves = max(0, int(max_moves or 0))
        self.skill_level = skill_level
        self.poll_interval = max(0.3, float(poll_interval or 1.0))
        self.opponent_timeout = max(10.0, float(opponent_timeout))

        self.hwnd = None
        self.window_title = ""
        self.templates = None
        self.bottom = "white"
        self.user_color = "white"
        self.board = None
        self.geometry = None
        self.moves = []
        self.moves_played = 0
        self.status = "idle"
        self.last_error = ""
        self._stop = threading.Event()
        self._thread = None
        self._engine = None
        self._pyautogui = None
        self._lock = threading.RLock()
        self._last_opponent_san = ""

    # ------------------------------------------------------------
    # инициализация
    # ------------------------------------------------------------

    def prepare(self):
        self._pyautogui = _ensure_windows_ready()
        try:
            from app import proxy

            proxy.refresh()
        except Exception:
            pass
        self.status = "initializing"
        self.hwnd, self.window_title, rect = find_chess_window(
            self.window_title_hint
        )
        window_image = self._update_geometry_from_capture()
        board_rgb = self._crop_board(window_image)
        if board_rgb is None:
            raise RuntimeError(
                "Не вижу шахматную доску в окне. Откройте партию так, "
                "чтобы доска была видна целиком."
            )
        templates = load_templates()
        vision_state = None
        vision_error = ""
        try:
            vision_state = vision_board_state(window_image)
        except Exception as error:
            vision_error = str(error)
            log.info(f"[CHESS] Vision недоступен: {error}")
        if vision_state is None:
            if templates is None:
                raise RuntimeError(
                    "Не удалось распознать доску через Groq Vision: "
                    + (vision_error or "неизвестная ошибка")
                )
            self.bottom = "white"
            placement = None
            turn_default = "white"
        else:
            self.bottom = vision_state["bottom"]
            placement = None
            turn_default = vision_state["side_to_move"]
        if templates is None:
            if vision_state is None:
                raise RuntimeError(
                    "Для первой калибровки нужен Groq Vision "
                    "(GROQ_API_KEY в .env)."
                )
            placement = _placement_from_vision_state(vision_state)
            display_rows = display_rows_from_placement(
                placement, self.bottom
            )
            fresh = build_templates(board_rgb, display_rows)
            if not all(piece in fresh for piece in TEMPLATE_TYPES):
                raise RuntimeError(
                    "На доске не хватает типов фигур для калибровки. "
                    "Начните новую партию с начальной позиции."
                )
            # Дополняем уже сохранённые шаблоны новыми, если они есть.
            old = load_templates() or {}
            merged = dict(old)
            merged.update(fresh)
            self.templates = merged
            save_templates(merged)
        else:
            self.templates = templates
            recognized, score = recognize_board(board_rgb, templates)
            try:
                recognized_placement = placement_white_from_display(
                    recognized, self.bottom
                )
            except ValueError:
                recognized_placement = None
            valid = bool(
                recognized_placement
                and _placement_is_valid(recognized_placement)
            )
            if valid and score >= 0.55:
                placement = recognized_placement
            else:
                if vision_state is None:
                    raise RuntimeError(
                        "Не удалось распознать позицию на доске."
                    )
                placement = _placement_from_vision_state(vision_state)

        if self.play_as in ("white", "black"):
            self.user_color = self.play_as
        else:
            self.user_color = self.bottom

        side = str(turn_default or "").strip().lower()
        if side not in ("white", "black"):
            if placement == START_PLACEMENT:
                side = "white"
            else:
                side = self.user_color
        try:
            self.board = build_board(placement, _color_letter(side))
        except ValueError:
            # Пробуем противоположную очередь хода (Vision мог ошибиться).
            self.board = build_board(
                placement,
                _color_letter(
                    "black" if side == "white" else "white"
                ),
            )
        self.status = "ready"
        return self

    def _crop_board(self, window_image):
        import numpy as np

        rgb = np.array(window_image.convert("RGB"))
        bbox = find_board_bbox(rgb)
        if bbox is None:
            return None
        x, y, w, h = bbox
        return rgb[y:y + h, x:x + w]

    def _update_geometry_from_capture(self):
        import numpy as np
        import win32gui

        rect = win32gui.GetWindowRect(self.hwnd)
        window_image = _capture_window_rgb(self.hwnd)
        rgb = np.array(window_image.convert("RGB"))
        bbox = find_board_bbox(rgb)
        if bbox is None:
            if self.geometry is None:
                raise RuntimeError(
                    "Не вижу шахматную доску в окне браузера."
                )
            return window_image
        x, y, w, h = bbox
        self.geometry = BoardGeometry(
            img_left=x,
            img_top=y,
            width=w,
            height=h,
            window_left=int(rect[0]),
            window_top=int(rect[1]),
        )
        return window_image

    # ------------------------------------------------------------
    # распознавание текущей позиции
    # ------------------------------------------------------------

    def _recognize_now(self):
        """Снимок окна -> (placement, rows, score, window_image)."""

        window_image = _capture_window_rgb(self.hwnd)
        board_rgb = self._crop_board(window_image)
        if board_rgb is None:
            raise RuntimeError("Доска не найдена на снимке окна.")
        rows, score = recognize_board(board_rgb, self.templates)
        placement = placement_white_from_display(rows, self.bottom)
        if _placement_is_valid(placement) and score >= 0.55:
            return placement, rows, score, window_image
        # Резерв: спрашиваем Vision по свежему снимку окна.
        via_vision = vision_placement_from_window(window_image)
        return via_vision, rows, score, window_image

    def _recognize_stable(self, attempts=3, delay=0.25):
        """Несколько попыток, чтобы переждать анимацию хода."""

        last_error = None
        for index in range(max(1, int(attempts))):
            try:
                result = self._recognize_now()
                if index < attempts - 1:
                    time.sleep(delay)
                    try:
                        check = self._recognize_now()
                    except Exception:
                        continue
                    if check[0] != result[0]:
                        result = check
                return result
            except Exception as error:
                last_error = error
                time.sleep(delay)
        raise RuntimeError(
            f"Не удалось распознать позицию: {last_error}"
        )

    def sync_board(self, wait_seconds=0.0):
        """Синхронизирует внутреннюю доску с экраном."""

        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while True:
            placement, _rows, _score, _img = self._recognize_stable(
                attempts=2, delay=0.2
            )
            board = self.board
            if placement == board.board_fen():
                return None
            move = _find_move_to_placement(board, placement)
            if move is not None:
                san = board.san(move)
                board.push(move)
                return san
            try:
                self.board = build_board(
                    placement, _color_letter(self.user_color)
                )
            except ValueError:
                pass
            else:
                return "(позиция синхронизирована)"
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.3)

    # ------------------------------------------------------------
    # выбор и выполнение хода
    # ------------------------------------------------------------

    def _ensure_engine(self):
        if self._engine is not None:
            return self._engine
        path = find_engine_path(self.config)
        if not path:
            return None
        try:
            self._engine = _StockfishEngine(
                path, skill_level=self.skill_level
            )
            log.info(f"[CHESS] Stockfish: {path}")
            return self._engine
        except Exception as error:
            log.info(f"[CHESS] Не удалось запустить Stockfish: {error}")
            self._engine = None
            return None

    def _choose_move(self):
        board = self.board
        if board.is_game_over():
            raise RuntimeError("Партия уже завершена.")
        if not _is_user_turn(board, self.user_color):
            raise RuntimeError("Сейчас ход соперника.")
        engine = self._ensure_engine()
        if engine is not None:
            move = engine.best_move(board, self.move_time)
            if move is not None:
                return move
        return _llm_best_move(board)

    def _square_center(self, square_name):
        import chess

        if self.board is not None and self.geometry is None:
            raise RuntimeError("Доска ещё не найдена.")
        # Координаты клетки в системе снимка окна.
        # Ориентация: при bottom == white внизу белые (a1 слева снизу),
        # при bottom == black доска повёрнута на 180 градусов.
        square = chess.parse_square(square_name)
        file_idx = chess.square_file(square)
        rank_idx = chess.square_rank(square)  # 0..7 от белых
        if self.bottom == "black":
            row = rank_idx            # топ — 1-я горизонталь
            col = 7 - file_idx        # слева — h
        else:
            row = 7 - rank_idx
            col = file_idx
        return self.geometry.screen_point(row, col)

    def _click(self, point):
        x, y = point
        try:
            self._pyautogui.moveTo(x, y, duration=0.05)
            self._pyautogui.click()
        except Exception as error:
            raise RuntimeError(f"Ошибка клика мышью: {error}") from error

    def _drag(self, start, end):
        try:
            self._pyautogui.moveTo(start[0], start[1], duration=0.05)
            self._pyautogui.mouseDown()
            time.sleep(0.05)
            self._pyautogui.moveTo(end[0], end[1], duration=0.25)
            time.sleep(0.05)
            self._pyautogui.mouseUp()
        except Exception as error:
            raise RuntimeError(f"Ошибка перетаскивания: {error}") from error

    def _expected_placement(self, move):
        candidate = self.board.copy()
        candidate.push(move)
        return candidate

    def _wait_for_our_move(self, move, timeout=1.8):
        """Ждёт применения нашего хода.

        Возвращает (applied, opponent_move). ``opponent_move`` не None,
        если бот успел ответить раньше, чем мы сняли следующий кадр.
        """

        after = self._expected_placement(move)
        expected = after.board_fen()
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            time.sleep(0.15)
            try:
                placement, _rows, _score, _img = self._recognize_now()
            except Exception:
                continue
            if placement == expected:
                return True, None
            opponent_move = _find_move_to_placement(after, placement)
            if opponent_move is not None:
                return True, opponent_move
        return False, None

    def make_our_move(self):
        import chess

        board = self.board
        if board.is_game_over():
            raise RuntimeError("Партия уже завершена.")
        if not _is_user_turn(board, self.user_color):
            raise RuntimeError("Сейчас ход соперника.")
        move = self._choose_move()
        san = board.san(move)
        uci = chess.Board.uci(board, move)
        if not _force_foreground(self.hwnd):
            log.info("[CHESS] Не удалось вывести окно на передний план.")
        self._update_geometry_from_capture()
        source = self._square_center(chess.square_name(move.from_square))
        target = self._square_center(chess.square_name(move.to_square))
        applied = False
        opponent_reply = None
        # Вариант 1: клик по исходной клетке, затем по целевой.
        self._click(source)
        time.sleep(0.18)
        self._click(target)
        applied, opponent_reply = self._wait_for_our_move(
            move, timeout=1.6
        )
        if not applied:
            # Вариант 2: перетаскивание фигуры.
            self._drag(source, target)
            applied, opponent_reply = self._wait_for_our_move(
                move, timeout=2.0
            )
        if not applied and move.promotion:
            # Возможно, открылся выбор фигуры превращения — жмём «ферзь».
            try:
                self._pyautogui.press("q")
            except Exception:
                pass
            applied, opponent_reply = self._wait_for_our_move(
                move, timeout=1.5
            )
        if not applied:
            raise RuntimeError(
                f"Ход {san} ({uci}) не применился на доске за отведённое "
                "время. Проверьте окно игры."
            )
        board.push(move)
        self._last_opponent_san = ""
        if opponent_reply is not None:
            try:
                reply_san = board.san(opponent_reply)
                board.push(opponent_reply)
                self._last_opponent_san = reply_san
            except Exception as error:
                log.info(
                    f"[CHESS] Не удалось применить ответ соперника: {error}"
                )
        return san, uci

    def wait_for_opponent(self, timeout=None):
        """Ждёт хода соперника и возвращает его SAN или None при таймауте."""

        board = self.board
        if _is_user_turn(board, self.user_color):
            return None
        timeout = (
            self.opponent_timeout if timeout is None else float(timeout)
        )
        deadline = time.monotonic() + max(1.0, timeout)
        expected_side = _color_letter(self.user_color)
        while not self._stop.is_set():
            if time.monotonic() >= deadline:
                return None
            time.sleep(self.poll_interval)
            try:
                placement, _rows, _score, _img = self._recognize_now()
            except Exception:
                continue
            if placement == board.board_fen():
                continue
            move = _find_move_to_placement(board, placement)
            if move is not None:
                san = board.san(move)
                board.push(move)
                return san
            # Расстановка не совпала ни с одним легальным ходом —
            # возможно, анимация или сбой распознавания. Пробуем ещё раз
            # через короткую паузу, затем синхронизируем доску.
            time.sleep(0.3)
            try:
                placement2, _r, _s, _i = self._recognize_now()
            except Exception:
                continue
            if placement2 != placement:
                continue
            try:
                new_board = build_board(placement2, expected_side)
            except ValueError:
                continue
            self.board = new_board
            return "(позиция синхронизирована)"

    # ------------------------------------------------------------
    # фоновая партия
    # ------------------------------------------------------------

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        if self.is_running():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="JARVIS-Chess",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self._stop.set()

    def close(self):
        self._stop.set()
        self._close_engine()

    def _close_engine(self):
        engine = self._engine
        self._engine = None
        if engine is not None:
            try:
                engine.close()
            except Exception:
                pass

    def _result_message(self):
        board = self.board
        if board is None or not board.is_game_over():
            return ""
        try:
            outcome = board.outcome(claim_draw=True)
        except TypeError:
            outcome = board.outcome()
        if outcome is None:
            return "Партия завершена."
        winner = outcome.winner
        if winner is None:
            result = "ничья"
        elif winner == (_color_letter(self.user_color) == "w"):
            result = "победа!"
        else:
            result = "поражение"
        reason = ""
        if board.is_checkmate():
            reason = " (мат)"
        elif board.is_stalemate():
            reason = " (пат)"
        elif board.is_insufficient_material():
            reason = " (недостаточно материала)"
        return f"Партия завершена: {result}{reason}."

    def _finish(self, message="", speak=True, status="finished"):
        self.status = status
        if message:
            self.last_error = message if status == "error" else self.last_error
            _notify(message, speak=speak)
        self._close_engine()

    def _run(self):
        try:
            self.status = "playing"
            _notify(
                "Шахматы: начинаю партию, окно "
                f"«{self.window_title}»."
            )
            while not self._stop.is_set():
                board = self.board
                if board.is_game_over():
                    message = self._result_message()
                    self._finish(message, speak=True)
                    return
                if self.max_moves and self.moves_played >= self.max_moves:
                    self._finish(
                        f"Шахматы: остановился после {self.moves_played} "
                        "ходов.",
                        speak=True,
                        status="stopped",
                    )
                    return
                if _is_user_turn(board, self.user_color):
                    self.status = "playing"
                    try:
                        san, uci = self.make_our_move()
                    except Exception as error:
                        self._finish(
                            f"Шахматы: не смог сделать ход — {error}",
                            speak=True,
                            status="error",
                        )
                        return
                    self.moves_played += 1
                    self.moves.append(("us", san, uci))
                    _notify(
                        f"Шахматы: мой ход {san} ({uci})."
                    )
                    early_reply = self._last_opponent_san
                    self._last_opponent_san = ""
                    if early_reply:
                        self.moves.append(
                            ("opponent", early_reply, "")
                        )
                        _notify(
                            f"Шахматы: соперник — {early_reply}."
                        )
                    if self._stop.is_set():
                        break
                    if self.board.is_game_over():
                        continue
                    if _is_user_turn(self.board, self.user_color):
                        # Соперник уже ответил — сразу наш ход.
                        continue
                # Ждём ход соперника.
                self.status = "waiting_opponent"
                opponent_san = self.wait_for_opponent()
                if self._stop.is_set():
                    break
                if opponent_san is None:
                    self._finish(
                        "Шахматы: соперник не сделал ход за "
                        f"{int(self.opponent_timeout)} с — останавливаюсь.",
                        speak=True,
                        status="error",
                    )
                    return
                if opponent_san != "(позиция синхронизирована)":
                    self.moves.append(("opponent", opponent_san, ""))
                    _notify(f"Шахматы: соперник — {opponent_san}.")
            if self._stop.is_set():
                self.status = "stopped"
                _notify("Шахматы: остановил игру.", speak=True)
        except Exception as error:
            self.status = "error"
            self.last_error = f"{type(error).__name__}: {error}"
            _notify(f"Шахматы: ошибка — {error}", speak=True)
        finally:
            self._close_engine()

    def public_status(self):
        board = self.board
        return {
            "running": self.is_running(),
            "status": self.status,
            "window": self.window_title,
            "user_color": self.user_color,
            "bottom": self.bottom,
            "move_time": self.move_time,
            "moves_played": self.moves_played,
            "moves": list(self.moves[-20:]),
            "fen": board.fen() if board is not None else "",
            "game_over": bool(board and board.is_game_over()),
            "last_error": self.last_error,
        }


# ============================================================
# ПУБЛИЧНЫЕ ФУНКЦИИ ДЛЯ ИНСТРУМЕНТОВ
# ============================================================

_SESSION = None
_SESSION_LOCK = threading.RLock()


def start_session(
    window_title="",
    play_as="auto",
    move_time=None,
    max_moves=0,
    skill_level=None,
):
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is not None and _SESSION.is_running():
            raise RuntimeError(
                "Шахматный агент уже играет. Скажите «стоп шахматы», "
                "чтобы остановить текущую партию."
            )
        session = ChessSession(
            window_title=window_title,
            play_as=play_as,
            move_time=move_time,
            max_moves=max_moves,
            skill_level=skill_level,
        )
        _SESSION = session
    try:
        session.prepare()
    except Exception:
        with _SESSION_LOCK:
            if _SESSION is session:
                _SESSION = None
        session.close()
        raise
    session.start()
    return {
        "message": (
            f"Шахматный агент запущен: окно «{session.window_title}», "
            f"играю за {_COLOR_RU.get(session.user_color, session.user_color)}, "
            f"время на ход {session.move_time:.1f} с."
        ),
        "user_color": session.user_color,
        "board": session.board.fen(),
    }


def stop_session():
    global _SESSION
    with _SESSION_LOCK:
        session = _SESSION
    if session is None:
        return {"message": "Шахматный агент сейчас не играет.", "running": False}
    session.stop()
    thread = session._thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=3.0)
    if thread is not None and thread.is_alive():
        return {
            "message": "Останавливаю шахматного агента…",
            "running": True,
        }
    session.close()
    with _SESSION_LOCK:
        if _SESSION is session:
            _SESSION = None
    return {"message": "Шахматный агент остановлен.", "running": False}


def session_status():
    with _SESSION_LOCK:
        session = _SESSION
    if session is None:
        return {"running": False, "status": "idle"}
    return session.public_status()


def format_status(status=None):
    status = session_status() if status is None else status
    if status.get("status") == "idle":
        return "Шахматный агент сейчас не играет."
    parts = [
        f"Статус: {status.get('status')}",
        f"Активен: {'да' if status.get('running') else 'нет'}",
        f"Окно: {status.get('window') or '—'}",
        f"Играю за: {status.get('user_color')}",
        f"Ходов сделано: {status.get('moves_played', 0)}",
    ]
    moves = status.get("moves") or []
    if moves:
        tail = []
        for side, san, _uci in moves[-8:]:
            who = "мы" if side == "us" else "соперник"
            tail.append(f"{who}: {san}")
        parts.append("Последние ходы: " + ", ".join(tail))
    if status.get("game_over"):
        parts.append("Партия завершена.")
    if status.get("last_error"):
        parts.append(f"Ошибка: {status['last_error']}")
    return "\n".join(parts)


def _normalize_command(text):
    raw = str(text or "").strip().lower().replace("ё", "е")
    raw = re.sub(r"[!?.,;:…]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def detect_command(text):
    """Определяет прямую голосовую/текстовую команду по шахматам.

    Возвращает ``"start"``, ``"move"``, ``"stop"``, ``"status"`` или None.
    Нужна, чтобы команды не зависели от того, решит ли LLM вызвать
    инструмент (модель может просто ответить текстом).
    """

    raw = _normalize_command(text)
    if not raw:
        return None
    has_chess = bool(re.search(r"\b(шахмат\w*|chess)\b", raw))
    has_session = _SESSION is not None
    stop_verbs = (
        r"стоп|останови\w*|остановить|прекрати\w*|хватит|выключи\w*|"
        r"не играй|stop"
    )
    if re.search(rf"\b({stop_verbs})\b", raw) and (
        has_chess or has_session
    ):
        return "stop"
    if re.search(
        r"\b(статус\w*|состояние|как там|что с|как дела|как игра)\b",
        raw,
    ) and has_chess:
        return "status"
    if has_chess and re.search(
        r"\b(статус\w*|как там|что с)\b", raw
    ):
        return "status"
    move_phrase = (
        r"\b(сделай|сделать|сходи|сходить|твой ход|ходи)\b.*\bход\b"
        r"|\bсделай ход\b|\bсходи\b|\bтвой ход\b"
    )
    if re.search(move_phrase, raw) and (has_chess or has_session):
        return "move"
    start_verbs = (
        r"сыграй\w*|сыграем|играй\w*|играем|играть|начни\w*|начинай\w*|"
        r"запусти\w*|запускай\w*|play|start"
    )
    if re.search(rf"\b({start_verbs})\b", raw) and (
        has_chess or re.search(r"\bза меня\b", raw)
    ):
        return "start"
    if has_session and re.search(
        r"\b(запусти\w*|продолжай\w*|продолжи\w*|давай дальше|"
        r"играй дальше|restart|continue)\b",
        raw,
    ):
        return "start"
    return None


def handle_command(action):
    """Выполняет прямую команду из detect_command и возвращает ответ."""

    action = str(action or "").strip().lower()
    if action == "status":
        return format_status()
    if action == "stop":
        return stop_session()["message"]
    if action == "start":
        if _SESSION is not None and _SESSION.is_running():
            return (
                "Шахматный агент уже играет. Скажите «стоп шахматы», "
                "чтобы остановить, или «статус шахмат»."
            )
        result = start_session()
        return (
            result["message"]
            + " Скажите «стоп шахматы», чтобы остановить партию."
        )
    if action == "move":
        if _SESSION is not None and _SESSION.is_running():
            return (
                "Шахматный агент уже играет в фоне — ходы делает сам. "
                "Скажите «стоп шахматы», чтобы остановить."
            )
        return move_once(wait_seconds=15.0)
    raise ValueError(f"Неизвестная шахматная команда: {action}")


def move_once(
    window_title="",
    play_as="auto",
    move_time=None,
    wait_seconds=20.0,
    skill_level=None,
):
    """Один ход: дождаться соперника (если его очередь) и сходить."""

    with _SESSION_LOCK:
        if _SESSION is not None and _SESSION.is_running():
            raise RuntimeError(
                "Шахматный агент уже играет в фоне. Используйте "
                "«стоп шахматы», чтобы остановить, или «статус шахмат»."
            )
    session = ChessSession(
        window_title=window_title,
        play_as=play_as,
        move_time=move_time,
        skill_level=skill_level,
    )
    try:
        session.prepare()
        notes = []
        if session.board.is_game_over():
            return session._result_message() or "Партия уже завершена."
        if not _is_user_turn(session.board, session.user_color):
            opponent_san = session.wait_for_opponent(
                timeout=max(1.0, float(wait_seconds or 20.0))
            )
            if opponent_san is None:
                return (
                    "Сейчас ход соперника, он ещё не сходил — "
                    "попробуйте чуть позже."
                )
            if opponent_san != "(позиция синхронизирована)":
                notes.append(f"Соперник сходил: {opponent_san}.")
            if session.board.is_game_over():
                return (
                    " ".join(notes)
                    + " "
                    + (session._result_message() or "Партия завершена.")
                ).strip()
        san, uci = session.make_our_move()
        early_reply = session._last_opponent_san
        message = f"Ход сделан: {san} ({uci})."
        if notes:
            message = " ".join(notes) + " " + message
        if early_reply:
            message += f" Соперник ответил: {early_reply}."
        if session.board.is_game_over():
            message += " " + (session._result_message() or "")
        return message.strip()
    finally:
        session.close()
