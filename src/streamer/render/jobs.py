"""Очередь задач с приоритетами: превью > прокси > экспорт > нормализация ассета > STT.

Одновременно — одна задача кодирования видео (превью, прокси, экспорт, нормализация:
у потребительских карт NVIDIA ограничено число сессий NVENC) и до двух задач STT.
Снимки идут мимо очереди (до двух одновременно, см. `routes_clips`).

Исполнитель вида задачи регистрируется через `register`; он получает `JobContext`
с прогрессом и событием отмены и возвращает словарь результата (кладётся в `payload.result`).
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from streamer.db import Database, repo
from streamer.events import EventBus

log = logging.getLogger(__name__)

PRIORITY = {"preview": 1, "proxy": 2, "export": 3, "normalize_asset": 4, "stt": 5}
VIDEO_KINDS = frozenset({"preview", "proxy", "export", "normalize_asset"})
SLOTS = {"video": 1, "stt": 2}
PROGRESS_EVERY_S = 0.5


def slot_of(kind: str) -> str:
    return "video" if kind in VIDEO_KINDS else "stt"


@dataclass
class Job:
    id: str
    kind: str
    clip_id: str | None
    payload: dict[str, Any]
    priority: int
    created_at: int


@dataclass
class JobContext:
    job: Job
    cancel: asyncio.Event
    _report: Callable[[float], None]

    def progress(self, fraction: float) -> None:
        self._report(fraction)


Runner = Callable[[Job, JobContext], Awaitable[dict[str, Any] | None]]


@dataclass
class _Running:
    job: Job
    task: asyncio.Task[None]
    cancel: asyncio.Event = field(default_factory=asyncio.Event)


class JobQueue:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self.db = db
        self.bus = bus
        self._runners: dict[str, Runner] = {}
        self._heap: list[tuple[int, int, int, str]] = []
        self._queued: dict[str, Job] = {}
        self._running: dict[str, _Running] = {}
        self._wake = asyncio.Event()
        self._counter = itertools.count()
        self._dispatcher: asyncio.Task[None] | None = None

    def register(self, kind: str, runner: Runner) -> None:
        self._runners[kind] = runner

    # --- жизненный цикл ---

    async def start(self) -> None:
        for row in await self.db.run(repo.jobs_recover):
            self._push(self._job(row))
        self._dispatcher = asyncio.create_task(self._dispatch(), name="job-queue")

    async def stop(self) -> None:
        if self._dispatcher is not None:
            self._dispatcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dispatcher
        for r in list(self._running.values()):
            r.task.cancel()
        await asyncio.gather(*(r.task for r in self._running.values()),
                             return_exceptions=True)

    # --- постановка и отмена ---

    async def submit(self, kind: str, clip_id: str | None,
                     payload: dict[str, Any] | None = None) -> str:
        if kind not in PRIORITY:
            raise ValueError(f"неизвестный вид задачи: {kind}")
        job_id = str(uuid.uuid4())
        body = payload or {}
        await self.db.run(repo.jobs_insert, job_id=job_id, kind=kind, clip_id=clip_id,
                          payload=body, priority=PRIORITY[kind])
        self._push(Job(job_id, kind, clip_id, body, PRIORITY[kind], int(time.time() * 1000)))
        return job_id

    async def cancel(self, job_id: str) -> bool:
        if job_id in self._queued:
            del self._queued[job_id]
            await self._finish(job_id, None, "cancelled")
            return True
        running = self._running.get(job_id)
        if running is not None:
            running.cancel.set()
            running.task.cancel()
            return True
        return False

    async def cancel_clip(self, clip_id: str, kinds: set[str]) -> int:
        ids = [j.id for j in list(self._queued.values()) + [r.job for r in
               self._running.values()] if j.clip_id == clip_id and j.kind in kinds]
        for job_id in ids:
            await self.cancel(job_id)
        return len(ids)

    def active(self) -> list[Job]:
        return [r.job for r in self._running.values()] + list(self._queued.values())

    # --- внутреннее ---

    @staticmethod
    def _job(row: dict[str, Any]) -> Job:
        return Job(row["id"], row["kind"], row["clip_id"], row["payload"], row["priority"],
                   row["created_at"])

    def _push(self, job: Job) -> None:
        self._queued[job.id] = job
        heapq.heappush(self._heap, (job.priority, job.created_at, next(self._counter), job.id))
        self._wake.set()

    def _busy(self, slot: str) -> int:
        return sum(1 for r in self._running.values() if slot_of(r.job.kind) == slot)

    def _pick(self) -> Job | None:
        skipped: list[tuple[int, int, int, str]] = []
        found = None
        while self._heap:
            item = heapq.heappop(self._heap)
            job = self._queued.get(item[3])
            if job is None:
                continue  # отменена
            if self._busy(slot_of(job.kind)) < SLOTS[slot_of(job.kind)]:
                found = job
                break
            skipped.append(item)
        for item in skipped:
            heapq.heappush(self._heap, item)
        return found

    async def _dispatch(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while (job := self._pick()) is not None:
                del self._queued[job.id]
                cancel = asyncio.Event()
                task = asyncio.create_task(self._run(job, cancel), name=f"job-{job.kind}")
                self._running[job.id] = _Running(job, task, cancel)

    async def _run(self, job: Job, cancel: asyncio.Event) -> None:
        runner = self._runners.get(job.kind)
        last = [0.0]

        def report(fraction: float) -> None:
            now = time.monotonic()
            if fraction < 1 and now - last[0] < PROGRESS_EVERY_S:
                return
            last[0] = now
            self.bus.publish("job_progress", {"job_id": job.id, "kind": job.kind,
                                              "clip_id": job.clip_id,
                                              "progress": round(fraction, 3)})

        status, error, result = "done", None, None
        try:
            await self.db.run(repo.jobs_set_status, job.id, "running")
            report(0.0)
            if runner is None:
                raise RuntimeError(f"нет исполнителя для задач {job.kind}")
            result = await runner(job, JobContext(job, cancel, report))
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception as e:
            log.exception("задача %s (%s) не выполнена", job.id, job.kind)
            status, error = "failed", str(e)[-2000:] or type(e).__name__
        finally:
            self._running.pop(job.id, None)
            self._wake.set()
        await self._finish(job.id, job, status, error=error, result=result)

    async def _finish(self, job_id: str, job: Job | None, status: str, *,
                      error: str | None = None, result: dict[str, Any] | None = None) -> None:
        row = await self.db.run(repo.jobs_get, job_id)
        payload = row["payload"] if row else {}
        if result is not None:
            payload = {**payload, "result": result}
        await self.db.run(repo.jobs_set_status, job_id, status, error=error,
                          progress=1.0 if status == "done" else None, payload=payload)
        self.bus.publish("job_done", {
            "job_id": job_id, "kind": row["kind"] if row else (job.kind if job else None),
            "clip_id": row["clip_id"] if row else None, "status": status, "error": error,
            "result": result})
