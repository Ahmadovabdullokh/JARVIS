"""Инструменты записи и воспроизведения действий пользователя."""

from app.recorder import get_recorder


def register(registry):

    @registry.tool(
        "automation_recorder_start",
        "Начать запись действий мыши и клавиатуры (до 3 минут).",
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": [],
        },
        category="automation",
        danger="confirm",
    )
    def automation_recorder_start(name=""):
        result = get_recorder().start(name)
        return (
            f"Запись «{result['name']}» начата. "
            "Покажите действие и скажите «стоп запись»."
        )

    @registry.tool(
        "automation_recorder_stop",
        "Остановить запись и сохранить сценарий.",
        {"type": "object", "properties": {}, "required": []},
        category="automation",
    )
    def automation_recorder_stop():
        result = get_recorder().stop()
        return (
            f"Запись «{result['name']}» сохранена: "
            f"{result['events']} событий, "
            f"{result['duration']:.1f} с."
        )

    @registry.tool(
        "automation_recorder_list",
        "Показать сохранённые записи действий.",
        {"type": "object", "properties": {}, "required": []},
        category="automation",
    )
    def automation_recorder_list():
        items = get_recorder().list()
        if not items:
            return "Записей нет."
        return "\n".join(
            f"{item['name']}: {item['events']} событий, "
            f"{float(item['duration']):.1f} с"
            for item in items
        )

    @registry.tool(
        "automation_recorder_replay",
        "Повторить записанный сценарий действий.",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "speed": {"type": "number"},
                "wait": {"type": "boolean"},
            },
            "required": ["name"],
        },
        category="automation",
        danger="confirm",
    )
    def automation_recorder_replay(name, speed=1.0, wait=False):
        result = get_recorder().replay(name, speed=speed, wait=wait)
        return (
            f"Воспроизведение «{result['name']}»: "
            f"{result['events']} событий."
        )

    @registry.tool(
        "automation_recorder_stop_playback",
        "Остановить воспроизведение записи.",
        {"type": "object", "properties": {}, "required": []},
        category="automation",
    )
    def automation_recorder_stop_playback():
        get_recorder().cancel()
        return "Воспроизведение остановлено."

    @registry.tool(
        "automation_recorder_delete",
        "Удалить запись действий.",
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        category="automation",
        danger="confirm",
    )
    def automation_recorder_delete(name):
        if get_recorder().delete(name):
            return f"Запись «{name}» удалена."
        return "Запись не найдена."
