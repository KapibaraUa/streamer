from __future__ import annotations

import asyncio
from typing import Any

from streamer.db import Database, repo
from streamer.events import EventBus
from streamer.render.jobs import Job, JobContext, JobQueue


class Recorder:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.concurrent = 0
        self.max_concurrent = 0

    async def __call__(self, job: Job, ctx: JobContext) -> dict[str, Any]:
        self.started.append(job.payload.get("name", job.kind))
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            gate = self.gates.setdefault(job.payload.get("name", job.kind), asyncio.Event())
            ctx.progress(0.5)
            await gate.wait()
            return {"ok": job.payload.get("name")}
        finally:
            self.concurrent -= 1


async def settle() -> None:
    # БД живёт в отдельном потоке: даём очереди время на переходы между потоками.
    await asyncio.sleep(0.15)


async def make_queue(db: Database) -> tuple[JobQueue, Recorder]:
    q = JobQueue(db, EventBus())
    rec = Recorder()
    for kind in ("preview", "proxy", "export", "normalize_asset", "stt"):
        q.register(kind, rec)
    await q.start()
    return q, rec


async def test_priority_and_single_video_slot(db: Database) -> None:
    q, rec = await make_queue(db)
    first = await q.submit("export", None, {"name": "export1"})
    await settle()
    assert rec.started == ["export1"]
    await q.submit("export", None, {"name": "export2"})
    await q.submit("stt", None, {"name": "stt1"})
    await q.submit("preview", None, {"name": "preview1"})
    await settle()
    assert rec.started == ["export1", "stt1"]  # STT идёт параллельно, видео ждёт слота
    rec.gates["export1"].set()
    await settle()
    assert rec.started[-1] == "preview1"       # превью раньше второго экспорта
    rec.gates["preview1"].set()
    await settle()
    assert rec.started[-1] == "export2"
    for g in ("export2", "stt1"):
        rec.gates[g].set()
    await settle()
    row = await db.run(repo.jobs_get, first)
    assert row is not None and row["status"] == "done"
    assert row["payload"]["result"] == {"ok": "export1"}
    await q.stop()


async def test_stt_two_slots(db: Database) -> None:
    q, rec = await make_queue(db)
    for i in range(3):
        await q.submit("stt", None, {"name": f"s{i}"})
    await settle()
    assert rec.started == ["s0", "s1"] and rec.max_concurrent == 2
    await q.stop()


async def test_cancel_by_clip_and_kind(db: Database) -> None:
    clip = "clip-1"
    await db.run(repo.clips_insert, clip_id=clip, channel_id=None, channel_name="x",
                 kind="manual", status="opened", window_start_ms=0, window_end_ms=1, reasons=[],
                 codec=None, width=None, height=None, sample_rate=None, bytes_=0,
                 expires_at=None)
    q, rec = await make_queue(db)
    bus_events: list[dict[str, Any]] = []
    async with q.bus.subscribe() as events:
        running = await q.submit("preview", clip, {"name": "p1"})
        queued = await q.submit("preview", clip, {"name": "p2"})
        export = await q.submit("export", clip, {"name": "e1"})
        await settle()
        assert await q.cancel_clip(clip, {"preview"}) == 2
        await settle()
        while not events.empty():
            bus_events.append(events.get_nowait().to_json())
    statuses = {j: (await db.run(repo.jobs_get, j))["status"]  # type: ignore[index]
                for j in (running, queued, export)}
    assert statuses[running] == "cancelled" and statuses[queued] == "cancelled"
    assert rec.started[-1] == "e1"  # слот освободился
    done = [e["payload"] for e in bus_events if e["type"] == "job_done"]
    assert {d["job_id"] for d in done} == {running, queued}
    assert any(e["type"] == "job_progress" for e in bus_events)
    await q.stop()


async def test_failure_recorded(db: Database) -> None:
    q = JobQueue(db, EventBus())

    async def boom(job: Job, ctx: JobContext) -> None:
        raise RuntimeError("ffmpeg упал")

    q.register("export", boom)
    await q.start()
    job_id = await q.submit("export", None)
    await settle()
    row = await db.run(repo.jobs_get, job_id)
    assert row is not None and row["status"] == "failed" and "ffmpeg упал" in row["error"]
    await q.stop()


async def test_recovery_after_restart(db: Database) -> None:
    for job_id, kind, status in [("a", "export", "running"), ("b", "preview", "queued"),
                                 ("c", "stt", "queued"), ("d", "preview", "running")]:
        await db.run(repo.jobs_insert, job_id=job_id, kind=kind, clip_id=None, payload={},
                     priority=1)
        await db.run(repo.jobs_set_status, job_id, status)
    q, rec = await make_queue(db)
    await settle()
    got = {j: (await db.run(repo.jobs_get, j))["status"]  # type: ignore[index]
           for j in "abcd"}
    assert got["b"] == got["d"] == "cancelled"
    assert got["a"] == got["c"] == "running"
    assert sorted(rec.started) == ["export", "stt"]
    await q.stop()
