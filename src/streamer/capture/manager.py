"""Управление каналами: по `ChannelWorker` на включённый канал, очистка буфера раз в 30 с."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

from streamer.capture.buffer import Buffer
from streamer.capture.channel_worker import ChannelWorker, Status, WorkerDeps
from streamer.config import Settings
from streamer.db import repo

log = logging.getLogger(__name__)

TRIM_INTERVAL_S = 30.0


class CaptureManager:
    def __init__(self, deps: WorkerDeps, settings: Callable[[], Settings]) -> None:
        self.deps = deps
        self.buffer: Buffer = deps.buffer
        self._settings = settings
        self._workers: dict[int, ChannelWorker] = {}
        self._statuses: dict[int, Status] = {}
        self._trim_task: asyncio.Task[None] | None = None
        self.paused = False

    # --- жизненный цикл ---

    async def start(self) -> None:
        closed = await self.deps.db.run(repo.sessions_close_dangling)
        if closed:
            log.info("закрыто сессий прошлого запуска: %d", closed)
        for ch in await self.deps.db.run(repo.channels_list):
            self._spawn(ch)
        self._trim_task = asyncio.create_task(self._trim_loop(), name="buffer-trim")

    async def stop(self) -> None:
        if self._trim_task is not None:
            self._trim_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._trim_task
        await asyncio.gather(*(w.stop() for w in self._workers.values()))

    def _spawn(self, channel: dict[str, Any]) -> ChannelWorker:
        w = ChannelWorker(channel, self.deps)
        self._workers[w.id] = w
        self._statuses[w.id] = w.status
        if channel["enabled"] and not self.paused:
            w.start()
        else:
            w.status.state = "disabled"
            w.status.reason = "пауза" if self.paused and channel["enabled"] else None
        return w

    # --- каналы ---

    async def add(self, channel_id: int) -> None:
        ch = await self.deps.db.run(repo.channels_get, channel_id)
        if ch is not None:
            self._spawn(ch)
            self.deps.bus.publish("channel_status", self._statuses[channel_id].to_json())

    async def remove(self, channel_id: int) -> None:
        w = self._workers.pop(channel_id, None)
        self._statuses.pop(channel_id, None)
        if w is not None:
            await w.stop()

    async def refresh(self, channel_id: int) -> None:
        """После изменения настроек канала: перезапустить с новыми значениями."""
        w = self._workers.pop(channel_id, None)
        if w is not None:
            await w.stop()
        await self.add(channel_id)

    def worker(self, channel_id: int) -> ChannelWorker | None:
        return self._workers.get(channel_id)

    def status(self, channel_id: int) -> dict[str, Any] | None:
        st = self._statuses.get(channel_id)
        return st.to_json() if st else None

    def statuses(self) -> list[dict[str, Any]]:
        return [s.to_json() for s in self._statuses.values()]

    def is_recording(self) -> bool:
        return any(s.state == "live" for s in self._statuses.values())

    # --- пауза из трея ---

    async def pause_all(self) -> None:
        self.paused = True
        await asyncio.gather(*(w.stop("disabled", "пауза") for w in self._workers.values()
                               if w.channel["enabled"]))

    async def resume_all(self) -> None:
        self.paused = False
        for w in self._workers.values():
            if w.channel["enabled"]:
                w.start()

    # --- очистка ---

    async def _trim_loop(self) -> None:
        while True:
            await asyncio.sleep(TRIM_INTERVAL_S)
            try:
                await self.trim_once()
            except Exception:
                log.exception("ошибка очистки буфера")

    async def trim_once(self, now_ms: int | None = None) -> int:
        window_ms = self._settings().buffer_window_min * 60_000
        deleted = 0
        for channel_id in await self.deps.db.run(repo.segments_channels):
            latest = await self.buffer.latest_stream_ms(channel_id)
            if latest is not None:
                deleted += await self.buffer.trim(channel_id, latest, window_ms)
        wall = now_ms if now_ms is not None else int(time.time() * 1000)
        for session_id in await self.deps.db.run(repo.sessions_ended_before, wall - window_ms):
            owner = await self.deps.db.run(repo.sessions_channel, session_id)
            if owner is not None:
                deleted += await self.buffer.drop_session(session_id, owner)
        return deleted

