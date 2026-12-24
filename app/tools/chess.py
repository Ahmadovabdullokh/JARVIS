"""Инструменты шахматного агента, играющего по экрану."""


def register(registry):

    @registry.tool(
        "chess_start",
        "Сыграть партию в шахматы на экране за пользователя. JARVIS "
        "смотрит на окно с шахматной доской (скриншот окна), распознаёт "
        "позицию, считает ходы Stockfish и кликает мышью. Работает в фоне: "
        "сам ждёт ход соперника и продолжает партию до победы/поражения "
        "или команды «стоп шахматы». Используй по просьбе «сыграй в "
        "шахматы», «играй за меня в шахматы».",
        {
            "type": "object",
            "properties": {
                "window_title": {
                    "type": "string",
                    "description": (
                        "Часть заголовка окна с игрой. Пусто — найти окно "
                        "с шахматами автоматически."
                    ),
                },
                "play_as": {
                    "type": "string",
                    "enum": ["auto", "white", "black"],
                    "description": (
                        "За кого играть: auto — сторона, которая внизу "
                        "доски."
                    ),
                },
                "move_time": {
                    "type": "number",
                    "description": (
                        "Секунд на обдумывание одного хода (по умолчанию "
                        "из config: chess.move_time)."
                    ),
                },
                "max_moves": {
                    "type": "integer",
                    "description": (
                        "Остановиться после N наших ходов; 0 — без лимита."
                    ),
                },
                "skill_level": {
                    "type": "integer",
                    "description": "Сила Stockfish 0..20 (по умолчанию 20).",
                },
            },
            "required": [],
        },
        category="screen",
        danger="confirm",
    )
    def chess_start(
        window_title="",
        play_as="auto",
        move_time=None,
        max_moves=0,
        skill_level=None,
    ):
        from app import chess_bot

        result = chess_bot.start_session(
            window_title=window_title,
            play_as=play_as,
            move_time=move_time,
            max_moves=int(max_moves or 0),
            skill_level=skill_level,
        )
        return (
            result["message"]
            + " Скажите «стоп шахматы», чтобы остановить партию."
        )

    @registry.tool(
        "chess_move",
        "Сделать один ход в шахматной партии на экране. Если сейчас ход "
        "соперника — подождать его (wait_seconds) и затем сделать свой. "
        "Для полноценной игры за пользователя лучше chess_start.",
        {
            "type": "object",
            "properties": {
                "window_title": {"type": "string"},
                "play_as": {
                    "type": "string",
                    "enum": ["auto", "white", "black"],
                },
                "move_time": {"type": "number"},
                "wait_seconds": {
                    "type": "number",
                    "description": "Сколько секунд ждать ход соперника.",
                },
            },
            "required": [],
        },
        category="screen",
        danger="confirm",
    )
    def chess_move(
        window_title="",
        play_as="auto",
        move_time=None,
        wait_seconds=20.0,
    ):
        from app import chess_bot

        return chess_bot.move_once(
            window_title=window_title,
            play_as=play_as,
            move_time=move_time,
            wait_seconds=float(wait_seconds or 20.0),
        )

    @registry.tool(
        "chess_stop",
        "Остановить шахматного агента, который играет в фоне.",
        {"type": "object", "properties": {}, "required": []},
        category="screen",
    )
    def chess_stop():
        from app import chess_bot

        return chess_bot.stop_session()["message"]

    @registry.tool(
        "chess_status",
        "Показать статус шахматного агента: идёт ли игра, чей ход, "
        "последние ходы, окно игры.",
        {"type": "object", "properties": {}, "required": []},
        category="screen",
    )
    def chess_status():
        from app import chess_bot

        status = chess_bot.session_status()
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
        if status.get("last_error"):
            parts.append(f"Ошибка: {status['last_error']}")
        return "\n".join(parts)
