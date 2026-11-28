"""Тесты постоянного планировщика автоматизаций."""

import threading
import time

import pytest

from app.scheduler import MIN_INTERVAL, Scheduler, _parse_at


class FakeRegistry:
    def __init__(self):
        self.calls = []
        self.done = threading.Event()

    def execute(self, tool, arguments):
        self.calls.append((tool, arguments))
        self.done.set()
        return "ok"


def test_interval_job_is_persisted(tmp_path):
    path = tmp_path / "jobs.json"
    scheduler = Scheduler(path)
    job = scheduler.add(
        "Ночная уборка",
        steps=[{"tool": "path_cleanup", "arguments": {}}],
        every_seconds=60,
    )

    assert job["id"]
    assert job["kind"] == "interval"
    assert job["every_seconds"] >= MIN_INTERVAL

    reloaded = Scheduler(path)
    jobs = reloaded.list()
    assert len(jobs) == 1
    assert jobs[0]["name"] == "Ночная уборка"
    assert jobs[0]["steps"][0]["tool"] == "path_cleanup"


def test_daily_job_has_next_run(tmp_path):
    scheduler = Scheduler(tmp_path / "jobs.json")
    job = scheduler.add("Утро", workflow="morning", at="09:30")
    assert job["kind"] == "daily"
    assert job["at"] == "09:30"
    assert job["next_run"] > time.time()


def test_remove_by_name_and_id(tmp_path):
    scheduler = Scheduler(tmp_path / "jobs.json")
    first = scheduler.add("A", steps=[{"tool": "x"}], every_seconds=10)
    second = scheduler.add("B", steps=[{"tool": "y"}], every_seconds=10)

    assert scheduler.remove("A") == 1
    assert len(scheduler.list()) == 1
    assert scheduler.list()[0]["id"] == second["id"]
    assert scheduler.remove(first["id"]) == 0


def test_toggle_and_invalid_schedule(tmp_path):
    scheduler = Scheduler(tmp_path / "jobs.json")
    job = scheduler.add("A", steps=[{"tool": "x"}], every_seconds=10)
    updated = scheduler.set_enabled(job["id"], False)
    assert not updated["enabled"]

    with pytest.raises(ValueError):
        scheduler.add("B", steps=[{"tool": "x"}])
    with pytest.raises(ValueError):
        scheduler.add("C", steps=[{"tool": "x"}], at="25:99")
    with pytest.raises(ValueError):
        _parse_at("no-time")


def test_run_now_calls_workflow_run(tmp_path):
    registry = FakeRegistry()
    scheduler = Scheduler(tmp_path / "jobs.json")
    scheduler.start(registry)
    try:
        job = scheduler.add(
            "Сразу",
            steps=[{"tool": "volume_up", "arguments": {}}],
            every_seconds=3600,
        )
        started = scheduler.run_now(job["id"])
        assert started is not None
        assert registry.done.wait(2.0)
        assert registry.calls[0][0] == "workflow_run"
        assert registry.calls[0][1]["steps"][0]["tool"] == "volume_up"
    finally:
        scheduler.stop()


def test_run_now_requires_started_scheduler(tmp_path):
    scheduler = Scheduler(tmp_path / "jobs.json")
    job = scheduler.add("A", steps=[{"tool": "x"}], every_seconds=10)
    with pytest.raises(RuntimeError):
        scheduler.run_now(job["id"])
