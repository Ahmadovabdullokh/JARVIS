"""Постоянный планировщик автоматизаций JARVIS.

В отличие от ``schedule``-задач внутри ``app.tools.automation`` этот
планировщик:

* хранит задания в ``data/scheduler_jobs.json`` и переживает перезапуск;
* запускает сценарии в пуле потоков, не блокируя голосовой цикл;
* ведёт историю последних запусков и статусов;
* поддерживает интервалы и ежедневное время.

Задания описываются шагами формата ``workflow_run``:
``[{"tool": "volume_up", "arguments": {}}, ...]`` либо ссылкой на
сохранённый сценарий ``workflow``.
"""

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from app.logging import get_logger
from app.paths import DATA_DIR

log = get_logger(__name__)

JOBS_PATH = DATA_DIR / "scheduler_jobs.json"
HISTORY_LIMIT = 20
MIN_INTERVAL = 10.0


def _read_jobs(path):
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return jobs if isinstance(jobs, list) else []


def _valid_job(job):
    return isinstance(job, dict) and bool(job.get("id"))


def _parse_at(value):
    """Возвращает (hour, minute) из строки ``HH:MM``."""

    text = str(value or "").strip()
    try:
        hour, minute = text.split(":", 1)
        hour = int(hour)
        minute = int(minute)
    except (TypeError, ValueError):
        raise ValueError("Время должно быть в формате HH:MM.") from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Время должно быть в диапазоне 00:00–23:59.")
    return hour, minute


class Scheduler:

    def __init__(self, path=None):
        self.path = Path(path) if path else JOBS_PATH
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._jobs = [job for job in _read_jobs(self.path) if _valid_job(job)]
        self._registry = None
        self._executor = None
        self._running = False
        self._notify = None

    # ------------------------------------------------------------------
    # Управление
    # ------------------------------------------------------------------

    def start(self, registry, notify=None):
        with self._lock:
            self._registry = registry
            self._notify = notify
            if self._running:
                return self.status()
            self._stop.clear()
            self._executor = ThreadPoolExecutor(
                max_workers=2,
                thread_name_prefix="JARVIS-Scheduler",
            )
            self._thread = threading.Thread(
                target=self._loop,
                name="JARVIS-Scheduler",
                daemon=True,
            )
            self._running = True
            self._thread.start()
        log.info(
            "[SCHEDULER] Запущен, заданий: %s.",
            len(self._jobs),
        )
        return self.status()

    def stop(self):
        with self._lock:
            self._stop.set()
            thread = self._thread
            self._thread = None
            executor = self._executor
            self._executor = None
            self._running = False
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        log.info("[SCHEDULER] Остановлен.")

    @property
    def running(self):
        return self._running

    # ------------------------------------------------------------------
    # Задания
    # ------------------------------------------------------------------

    def add(
        self,
        name,
        steps=None,
        workflow=None,
        every_seconds=None,
        at=None,
        enabled=True,
    ):
        name = str(name or "").strip()
        if not name:
            raise ValueError("Укажите имя задания.")
        steps = list(steps or [])
        workflow = str(workflow or "").strip()
        if not steps and not workflow:
            raise ValueError("Нужны шаги или имя сохранённого сценария.")

        now = time.time()
        if every_seconds is not None:
            every_seconds = max(
                MIN_INTERVAL, float(every_seconds or MIN_INTERVAL)
            )
            kind = "interval"
            next_run = now + every_seconds
            at_value = None
        elif at is not None:
            hour, minute = _parse_at(at)
            kind = "daily"
            every_seconds = None
            at_value = f"{hour:02d}:{minute:02d}"
            next_run = self._next_daily(hour, minute, now)
        else:
            raise ValueError("Укажите every_seconds или at (HH:MM).")

        job = {
            "id": uuid.uuid4().hex[:8],
            "name": name,
            "kind": kind,
            "every_seconds": every_seconds,
            "at": at_value,
            "steps": steps,
            "workflow": workflow,
            "enabled": bool(enabled),
            "created_at": now,
            "next_run": next_run,
            "last_run": 0.0,
            "last_status": "",
            "runs": 0,
            "history": [],
        }
        with self._lock:
            self._jobs.append(job)
            self._save()
        self._emit("Добавлено задание: %s." % name)
        return dict(job)

    def list(self):
        with self._lock:
            return [dict(job) for job in self._jobs]

    def remove(self, identifier):
        key = str(identifier or "").strip()
        with self._lock:
            kept = [
                job
                for job in self._jobs
                if job.get("id") != key
                and str(job.get("name")) != key
            ]
            removed = len(self._jobs) - len(kept)
            self._jobs = kept
            if removed:
                self._save()
        return removed

    def set_enabled(self, identifier, enabled):
        key = str(identifier or "").strip()
        with self._lock:
            for job in self._jobs:
                if job.get("id") == key or str(job.get("name")) == key:
                    job["enabled"] = bool(enabled)
                    if enabled and not job.get("next_run"):
                        job["next_run"] = time.time()
                    self._save()
                    return dict(job)
        return None

    def run_now(self, identifier):
        key = str(identifier or "").strip()
        with self._lock:
            job = next(
                (
                    item
                    for item in self._jobs
                    if item.get("id") == key
                    or str(item.get("name")) == key
                ),
                None,
            )
            if job is None:
                return None
            executor = self._executor
        if executor is None:
            raise RuntimeError("Планировщик не запущен.")
        try:
            executor.submit(self._run_job, dict(job))
        except RuntimeError as error:
            raise RuntimeError("Планировщик не запущен.") from error
        return dict(job)

    # ------------------------------------------------------------------
    # Исполнение
    # ------------------------------------------------------------------

    def _loop(self):
        while not self._stop.is_set():
            try:
                if self._thread is not threading.current_thread():
                    break
                now = time.time()
                due = []
                executor = None
                with self._lock:
                    if self._thread is not threading.current_thread():
                        break
                    for job in self._jobs:
                        if not job.get("enabled", True):
                            continue
                        try:
                            next_run = float(job.get("next_run") or 0)
                        except (TypeError, ValueError):
                            next_run = 0.0
                        if next_run <= now:
                            due.append(dict(job))
                            job["next_run"] = self._advance(job, now)
                            job["last_run"] = now
                    if due:
                        self._save()
                        executor = self._executor
                if due and executor is not None:
                    for job in due:
                        try:
                            executor.submit(self._run_job, job)
                        except RuntimeError:
                            # Планировщик остановлен между проверкой и
                            # submit — задание не запускаем.
                            break
            except Exception as error:
                log.info(
                    "[SCHEDULER] Ошибка цикла: %s: %s",
                    type(error).__name__,
                    error,
                )
            self._stop.wait(1.0)

    def _advance(self, job, now):
        if job.get("kind") == "daily" and job.get("at"):
            try:
                hour, minute = _parse_at(job.get("at"))
            except ValueError:
                return now + 86400
            return self._next_daily(hour, minute, now + 1)
        try:
            interval = max(
                MIN_INTERVAL, float(job.get("every_seconds") or MIN_INTERVAL)
            )
        except (TypeError, ValueError):
            interval = MIN_INTERVAL
        return now + interval

    @staticmethod
    def _next_daily(hour, minute, after):
        moment = datetime.fromtimestamp(after)
        target = moment.replace(
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        )
        if target <= moment:
            target = target + timedelta(days=1)
        return target.timestamp()

    def _run_job(self, job):
        started = time.time()
        status = "ok"
        result = ""
        try:
            registry = self._registry
            if registry is None:
                raise RuntimeError("Реестр инструментов недоступен.")
            arguments = {
                "steps": job.get("steps") or None,
                "name": job.get("workflow") or None,
                "stop_on_error": True,
            }
            arguments = {
                key: value
                for key, value in arguments.items()
                if value is not None
            }
            result = str(
                registry.execute("workflow_run", arguments)
            )
            if "Ошибка" in result or "Таймаут" in result:
                status = "error"
        except Exception as error:
            status = "error"
            result = f"{type(error).__name__}: {error}"
            log.info(
                "[SCHEDULER] Задание «%s» упало: %s",
                job.get("name"),
                error,
            )
        elapsed = round(time.time() - started, 2)
        entry = {
            "at": time.time(),
            "status": status,
            "elapsed": elapsed,
            "result": result[:500],
        }
        with self._lock:
            for stored in self._jobs:
                if stored.get("id") != job.get("id"):
                    continue
                stored["last_status"] = status
                stored["runs"] = int(stored.get("runs") or 0) + 1
                history = list(stored.get("history") or [])
                history.append(entry)
                stored["history"] = history[-HISTORY_LIMIT:]
                break
            self._save()
        self._emit(
            "Задание «%s»: %s." % (job.get("name"), status)
        )

    def _emit(self, message):
        notify = self._notify
        if callable(notify):
            try:
                notify(message)
            except Exception:
                pass

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "saved_at": time.time(),
                "jobs": self._jobs,
            }
            temp = self.path.with_suffix(".tmp")
            temp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temp.replace(self.path)
        except OSError as error:
            log.info("[SCHEDULER] Не удалось сохранить задания: %s", error)

    def status(self):
        with self._lock:
            jobs = len(self._jobs)
            enabled = sum(
                1 for job in self._jobs if job.get("enabled", True)
            )
        return {
            "running": self._running,
            "jobs": jobs,
            "enabled": enabled,
        }


_SCHEDULER = None
_SCHEDULER_LOCK = threading.Lock()


def get_scheduler():
    global _SCHEDULER
    with _SCHEDULER_LOCK:
        if _SCHEDULER is None:
            _SCHEDULER = Scheduler()
        return _SCHEDULER


def reset_scheduler():
    """Сбрасывает singleton (тесты и перезагрузка конфигурации)."""

    global _SCHEDULER
    with _SCHEDULER_LOCK:
        old = _SCHEDULER
        _SCHEDULER = None
    if old is not None:
        old.stop()
