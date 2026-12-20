"""Инструменты звонков-уведомлений JARVIS."""

from app import call_service

_CALL_TAGS = (
    "звонок",
    "позвони",
    "перезвони",
    "набери",
    "напоминание",
    "call",
)


def register(registry):

    @registry.tool(
        "call_me",
        "Позвонить пользователю сейчас: на телефон/ПК поступит входящий "
        "звонок от JARVIS с голосовым сообщением.",
        {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "Что сообщить голосом во время звонка.",
                },
            },
            "required": [],
        },
        category="communication",
        tags=_CALL_TAGS,
    )
    def call_me(message=""):
        call = call_service.get_call_service().call_me(message)
        if not call:
            return (
                "Звонки отключены в настройках (calls.enabled). "
                "Включите их в разделе «Звонки»."
            )
        return f"Звоню пользователю: {call['text']}"

    @registry.tool(
        "call_when_done",
        "Позвонить пользователю, когда текущая задача завершится "
        "(успешно или с ошибкой). Используй, если пользователь просит "
        "«позвони, когда закончишь».",
        {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "Необязательный текст, который JARVIS "
                    "произнесёт в звонке вместо автоматического отчёта.",
                },
            },
            "required": [],
        },
        category="communication",
        tags=_CALL_TAGS,
    )
    def call_when_done(message=""):
        tasks = getattr(registry.context, "tasks", None)
        task_id = (
            tasks.current_task_id()
            if tasks is not None and hasattr(tasks, "current_task_id")
            else None
        )
        if not task_id:
            return (
                "Ошибка: нет активной задачи, к которой можно привязать "
                "звонок."
            )
        task = tasks.get(task_id)
        if not task:
            return "Ошибка: текущая задача не найдена."
        meta = task.get("meta")
        meta = dict(meta) if isinstance(meta, dict) else {}
        meta["call_on_finish"] = True
        custom = str(message or "").strip()
        if custom:
            meta["call_message"] = custom[:500]
        tasks.update(task_id, meta=meta)
        return "Хорошо, позвоню пользователю, когда задача завершится."

    @registry.tool(
        "call_later",
        "Позвонить пользователю через указанное число секунд "
        "(например, напомнить «пора заканчивать» через 10 минут).",
        {
            "type": "object",
            "properties": {
                "seconds": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 86400,
                    "description": "Через сколько секунд позвонить.",
                },
                "message": {
                    "type": "string",
                    "description": "Текст голосового сообщения.",
                },
                "title": {
                    "type": "string",
                    "description": "Заголовок звонка.",
                },
            },
            "required": ["seconds", "message"],
        },
        category="communication",
        tags=_CALL_TAGS,
    )
    def call_later(seconds=60, message="", title="Звонок-напоминание"):
        cfg = call_service.public_settings()
        if not cfg.get("enabled"):
            return (
                "Звонки отключены в настройках (calls.enabled). "
                "Включите их в разделе «Звонки»."
            )
        result = call_service.schedule_call(
            seconds,
            message,
            title=title or "Звонок-напоминание",
        )
        return (
            f"Звонок запланирован через "
            f"{int(round(result.get('delay_seconds', 0)))} с: "
            f"{result.get('text', '')}"
        )
