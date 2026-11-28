"""Инструменты постоянного планировщика автоматизаций."""

from app.scheduler import get_scheduler


def _find(identifier):
    key = str(identifier or "").strip()
    for job in get_scheduler().list():
        if job.get("id") == key or str(job.get("name")) == key:
            return job
    return None


def _format_job(job):
    schedule = ""
    if job.get("kind") == "daily":
        schedule = "ежедневно в " + str(job.get("at") or "?")
    else:
        try:
            seconds = int(float(job.get("every_seconds") or 0))
        except (TypeError, ValueError):
            seconds = 0
        schedule = f"каждые {seconds} с"
    state = "вкл" if job.get("enabled", True) else "выкл"
    target = job.get("workflow") or f"{len(job.get('steps') or [])} шагов"
    return (
        f"{job.get('id')} · {job.get('name')} · {schedule} · "
        f"{target} · {state} · запусков: {job.get('runs', 0)}"
    )


def register(registry):

    @registry.tool(
        "automation_job_add",
        "Добавить постоянное задание в планировщик JARVIS.",
        {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "steps": {"type": "array"},
                "workflow": {"type": "string"},
                "every_seconds": {"type": "number"},
                "at": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["name"],
        },
        category="automation",
        danger="confirm",
    )
    def automation_job_add(
        name,
        steps=None,
        workflow=None,
        every_seconds=None,
        at=None,
        enabled=True,
    ):
        scheduler = get_scheduler()
        if not scheduler.running:
            return "Планировщик не запущен."
        job = scheduler.add(
            name=name,
            steps=steps,
            workflow=workflow,
            every_seconds=every_seconds,
            at=at,
            enabled=enabled,
        )
        return "Задание добавлено: " + _format_job(job)

    @registry.tool(
        "automation_job_list",
        "Показать постоянные задания планировщика.",
        {"type": "object", "properties": {}, "required": []},
        category="automation",
    )
    def automation_job_list():
        jobs = get_scheduler().list()
        if not jobs:
            return "Постоянных заданий нет."
        return "\n".join(_format_job(job) for job in jobs)

    @registry.tool(
        "automation_job_remove",
        "Удалить постоянное задание по id или имени.",
        {
            "type": "object",
            "properties": {"id_or_name": {"type": "string"}},
            "required": ["id_or_name"],
        },
        category="automation",
        danger="confirm",
    )
    def automation_job_remove(id_or_name):
        removed = get_scheduler().remove(id_or_name)
        if not removed:
            return "Задание не найдено."
        return f"Удалено заданий: {removed}."

    @registry.tool(
        "automation_job_run",
        "Выполнить постоянное задание немедленно.",
        {
            "type": "object",
            "properties": {"id_or_name": {"type": "string"}},
            "required": ["id_or_name"],
        },
        category="automation",
        danger="confirm",
    )
    def automation_job_run(id_or_name):
        job = get_scheduler().run_now(id_or_name)
        if job is None:
            return "Задание не найдено."
        return f"Запущено: {job.get('name')}."

    @registry.tool(
        "automation_job_toggle",
        "Включить или выключить постоянное задание.",
        {
            "type": "object",
            "properties": {
                "id_or_name": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["id_or_name", "enabled"],
        },
        category="automation",
    )
    def automation_job_toggle(id_or_name, enabled=True):
        job = get_scheduler().set_enabled(id_or_name, enabled)
        if job is None:
            return "Задание не найдено."
        return _format_job(job)
