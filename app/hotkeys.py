"""Глобальные горячие клавиши, независимые от раскладки клавиатуры.

``pynput.keyboard.GlobalHotKeys`` сравнивает символы в текущей раскладке:
при русской раскладке ``Ctrl+Alt+S`` приходит как «ы», и хоткей
``<ctrl>+<alt>+s`` не срабатывает. Здесь комбинации разбираются в
виртуальные коды клавиш Windows (``VK_S = 0x53``), одинаковые для любой
раскладки, а нажатия сравниваются по VK, а не по символу.
"""

from __future__ import annotations

from app.logging import get_logger

log = get_logger(__name__)

# Виртуальные коды Windows. В низкоуровневый хук приходят левые/правые
# варианты модификаторов (0xA2/0xA3 и т.п.), поэтому каждому токену
# соответствует набор допустимых VK.
_MODIFIER_GROUPS = {
    "ctrl": (0xA2, 0xA3, 0x11),
    "ctrl_l": (0xA2, 0x11),
    "ctrl_r": (0xA3,),
    "alt": (0xA4, 0xA5, 0x12),
    "alt_l": (0xA4, 0x12),
    "alt_r": (0xA5,),
    "alt_gr": (0xA5,),
    "shift": (0xA0, 0xA1, 0x10),
    "shift_l": (0xA0, 0x10),
    "shift_r": (0xA1,),
    "cmd": (0x5B, 0x5C),
    "cmd_l": (0x5B,),
    "cmd_r": (0x5C,),
}

_NAMED_VK = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "backspace": 0x08,
    "esc": 0x1B,
    "escape": 0x1B,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "page_down": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}
for _index in range(1, 25):
    _NAMED_VK[f"f{_index}"] = 0x6F + _index


def parse_hotkey(text):
    """Разбирает ``'<ctrl>+<alt>+s'`` в кортеж наборов VK.

    Каждый элемент результата — ``frozenset`` допустимых виртуальных
    кодов для одного токена комбинации. Буквы и цифры переводятся в
    ASCII-коды верхнего регистра (VK_S = 0x53), поэтому комбинация
    работает в любой раскладке.
    """

    raw = str(text or "").strip()
    if not raw:
        raise ValueError("пустая комбинация")
    tokens = []
    current = ""
    in_angle = False
    for char in raw:
        if char == "<":
            in_angle = True
        elif char == ">":
            in_angle = False
        if char == "+" and not in_angle:
            if current.strip():
                tokens.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        tokens.append(current.strip())
    if not tokens:
        raise ValueError(raw)
    return tuple(_parse_token(token) for token in tokens)


def _parse_token(token):
    if token.startswith("<") and token.endswith(">"):
        name = token[1:-1].strip().lower()
        if name in _MODIFIER_GROUPS:
            return frozenset(_MODIFIER_GROUPS[name])
        if name in _NAMED_VK:
            return frozenset({_NAMED_VK[name]})
        if name.isdigit():
            vk = int(name)
            if 0 < vk < 256:
                return frozenset({vk})
        raise ValueError(token)
    if len(token) == 1 and token.isascii() and token.isalnum():
        return frozenset({ord(token.upper())})
    raise ValueError(token)


def event_vk(key):
    """Виртуальный код клавиши из события pynput (или None)."""

    vk = getattr(key, "vk", None)
    if vk is None:
        value = getattr(key, "value", None)
        vk = getattr(value, "vk", None)
    try:
        return int(vk) if vk is not None else None
    except (TypeError, ValueError):
        return None


class HotkeyListener:
    """Глобальный слушатель хоткеев по VK-кодам (через pynput).

    ``mapping`` — словарь ``{комбинация: callback}`` в формате pynput
    (``'<ctrl>+<alt>+s'``). Поднимает ``keyboard.Listener`` лениво, при
    ``start()``; события, сгенерированные программно (``injected``),
    игнорируются.
    """

    def __init__(self, mapping):
        self._targets = []
        for combination, callback in (mapping or {}).items():
            try:
                parsed = parse_hotkey(combination)
            except ValueError as error:
                log.info(
                    f"[HOTKEY] Пропущена комбинация {combination!r}: "
                    f"{error}"
                )
                continue
            if parsed and callable(callback):
                self._targets.append((str(combination), parsed, callback))
        self._pressed: set[int] = set()
        self._fired: set[int] = set()
        self._listener = None

    @property
    def combinations(self):
        return [combination for combination, _, _ in self._targets]

    def press(self, key, injected=False):
        if injected:
            return
        vk = event_vk(key)
        if vk is None:
            return
        self._pressed.add(vk)
        for index, (combination, groups, callback) in enumerate(
            self._targets
        ):
            if index in self._fired:
                continue
            if all(self._pressed & group for group in groups):
                self._fired.add(index)
                try:
                    callback()
                except Exception as error:
                    log.info(
                        f"[HOTKEY] Ошибка обработчика {combination!r}: "
                        f"{type(error).__name__}: {error}"
                    )

    def release(self, key, injected=False):
        if injected:
            return
        vk = event_vk(key)
        if vk is None:
            return
        self._pressed.discard(vk)
        for index, (_, groups, _) in enumerate(self._targets):
            if index in self._fired and any(
                vk in group for group in groups
            ):
                self._fired.discard(index)

    def start(self):
        if self._listener is not None:
            return True
        if not self._targets:
            return False
        try:
            from pynput import keyboard
        except Exception as error:
            log.info(f"[HOTKEY] pynput недоступен: {error}")
            return False
        try:
            listener = keyboard.Listener(
                on_press=self.press,
                on_release=self.release,
            )
            listener.daemon = True
            listener.start()
        except Exception as error:
            log.info(f"[HOTKEY] Не удалось запустить слушатель: {error}")
            return False
        self._listener = listener
        return True

    def stop(self):
        listener = self._listener
        self._listener = None
        self._pressed.clear()
        self._fired.clear()
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
