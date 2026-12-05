"""Конечный автомат канала: `offline → live → (reconnecting) → offline`, `blocked`, `disabled`.

Этап 2: в `live` работает только `HlsReader` (аудио, чат и детектор подключаются на этапе 5).
Каждый запуск `HlsReader` открывает новую сессию захвата; после повторного получения
ссылки новый читатель создаётся с `initial_gap='reconnect'`. Пока канал в `live`,
`resolve` не вызывается.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from streamer.capture import resolver
from streamer.capture.buffer import Buffer
from streamer.capture.errors import Blocked, PlaylistExpired, StreamEnded
from streamer.capture.hls_reader import HlsReader, OnGap, OnSegment, SegmentMeta
from streamer.db import Database, repo
from streamer.events import EventBus
from streamer.logging_setup import log_event
from streamer.timebase import GapReason

log = logging.getLogger(__name__)

State = Literal["offline", "live", "reconnecting", "blocked", "disabled"]
BLOCKED_DELAYS_S = (60.0, 300.0, 900.0)  # затем каждые 15 минут
MAX_EXPIRED_IN_A_ROW = 3


class Reader(Protocol):
    @property
    def segments_written(self) -> int: ...
    async def run(self) -> None: ...


ReaderFactory = Callable[..., Reader]
ResolveFn = Callable[[dict[str, Any]], Awaitable[resolver.ResolveResult]]
Sleep = Callable[[float], Awaitable[None]]


def default_reader_factory(url: str, platform: str, on_segment: OnSegment, on_gap: OnGap,
                           initial_gap: GapReason | None, fake_block: bool) -> Reader:
    return HlsReader(url, platform, on_segment, on_gap, initial_gap, fake_block=fake_block)


@dataclass
class WorkerDeps:
    db: Database
    buffer: Buffer
    bus: EventBus
    live_poll_s: Callable[[], float]
    resolve: ResolveFn = resolver.resolve
    reader_factory: ReaderFactory = default_reader_factory
    sleep: Sleep = asyncio.sleep
    dev: bool = False


@dataclass
class Status:
    channel_id: int
    state: State = "offline"
    reason: str | None = None
    since: int = field(default_factory=lambda: int(time.time() * 1000))
    session_id: int | None = None
    quality: str | None = None
    retry_at: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {"channel_id": self.channel_id, "state": self.state, "reason": self.reason,
                "since": self.since, "session_id": self.session_id, "quality": self.quality,
                "retry_at": self.retry_at}


class ChannelWorker:
    def __init__(self, channel: dict[str, Any], deps: WorkerDeps) -> None:
        self.channel = channel
        self.deps = deps
        self.status = Status(int(channel["id"]))
        self._task: asyncio.Task[None] | None = None
        self.last_segment_at: float | None = None

    @property
    def id(self) -> int:
        return int(self.channel["id"])

    # --- жизненный цикл ---

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"channel-{self.id}")

    async def stop(self, state: State = "disabled", reason: str | None = None) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._close_session()
        self._set(state, reason)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # --- состояние ---

    def _set(self, state: State, reason: str | None = None, *,
             retry_in_s: float | None = None) -> None:
        st = self.status
        changed = (st.state, st.reason) != (state, reason)
        st.state, st.reason = state, reason
        st.retry_at = int(time.time() * 1000 + retry_in_s * 1000) if retry_in_s else None
        if changed:
            st.since = int(time.time() * 1000)
            log.info("канал %s (%s): %s%s", self.channel["slug"], self.id, state,
                     f" — {reason}" if reason else "")
        self.deps.bus.publish("channel_status", st.to_json())

    async def _close_session(self) -> None:
        sid, self.status.session_id = self.status.session_id, None
        if sid is not None:
            await self.deps.buffer.close_session(sid)

    # --- основной цикл ---

    async def _run(self) -> None:
        blocked_count = 0
        while True:
            try:
                res = await self.deps.resolve(self.channel)
                await self._remember_chatroom(res)
                if isinstance(res, resolver.Live):
                    blocked_count = 0
                    await self._live(res)
                    continue  # после эфира сразу проверяем снова
                if isinstance(res, resolver.Blocked):
                    raise Blocked(res.reason)
                if isinstance(res, resolver.Error):
                    log.warning("канал %s: %s", self.channel["slug"], res.message)
                    self._set("offline", res.message, retry_in_s=self.deps.live_poll_s())
                else:
                    blocked_count = 0
                    self._set("offline", retry_in_s=self.deps.live_poll_s())
                await self.deps.sleep(self.deps.live_poll_s())
            except Blocked as e:
                delay = BLOCKED_DELAYS_S[min(blocked_count, len(BLOCKED_DELAYS_S) - 1)]
                blocked_count += 1
                await self._close_session()
                self._set("blocked", e.reason, retry_in_s=delay)
                log_event("channel_blocked", channel_id=self.id, reason=e.reason,
                          retry_s=delay)
                await self.deps.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # ошибка в коде не должна убить канал навсегда
                log.exception("канал %s: непредвиденная ошибка", self.channel["slug"])
                await self._close_session()
                self._set("offline", f"ошибка: {type(e).__name__}",
                          retry_in_s=self.deps.live_poll_s())
                await self.deps.sleep(self.deps.live_poll_s())

    async def _remember_chatroom(self, res: resolver.ResolveResult) -> None:
        room = getattr(res, "kick_chatroom_id", None)
        if room and self.channel.get("kick_chatroom_id") != room:
            self.channel["kick_chatroom_id"] = room
            await self.deps.db.run(repo.channels_update, self.id, kick_chatroom_id=room)

    async def _live(self, res: resolver.Live) -> None:
        """Одна трансляция: читатель, переподключения. Выход — канал снова `offline`."""
        url, quality = res.playlist_url, res.quality
        initial_gap: GapReason | None = None
        expired_in_a_row = 0
        fake_block = self.deps.dev and os.environ.get("STREAMER_FAKE_BLOCK") == self.channel["slug"]
        while True:
            session_id = await self.deps.buffer.open_session(self.id)
            self.status.session_id, self.status.quality = session_id, quality
            self._set("live")
            reader = self.deps.reader_factory(url, self.channel["platform"],
                                              self._on_segment(session_id), self._on_gap,
                                              initial_gap, fake_block)
            try:
                await reader.run()
                return  # читатель не должен завершаться сам; считаем эфир законченным
            except StreamEnded:
                log.info("канал %s: эфир закончился", self.channel["slug"])
                await self._close_session()
                self._set("offline")
                return
            except PlaylistExpired as e:
                await self._close_session()
                expired_in_a_row = 0 if reader.segments_written else expired_in_a_row
                expired_in_a_row += 1
                log.info("канал %s: ссылка устарела (%s), попытка %d", self.channel["slug"], e,
                         expired_in_a_row)
                if expired_in_a_row >= MAX_EXPIRED_IN_A_ROW:
                    self._set("offline", "ссылка на плейлист не работает",
                              retry_in_s=self.deps.live_poll_s())
                    await self.deps.sleep(self.deps.live_poll_s())
                    return
                self._set("reconnecting", str(e))
                again = await self.deps.resolve(self.channel)
                await self._remember_chatroom(again)
                if isinstance(again, resolver.Live):
                    url, quality, initial_gap = again.playlist_url, again.quality, "reconnect"
                    continue
                if isinstance(again, resolver.Blocked):
                    raise Blocked(again.reason) from None
                if isinstance(again, resolver.Error):
                    log.warning("канал %s: %s", self.channel["slug"], again.message)
                self._set("offline", retry_in_s=self.deps.live_poll_s())
                await self.deps.sleep(self.deps.live_poll_s())
                return

    def _on_segment(self, session_id: int) -> OnSegment:
        async def on_segment(data: bytes, meta: SegmentMeta) -> None:
            await self.deps.buffer.write_segment(self.id, session_id, data, meta)
            self.last_segment_at = time.monotonic()
        return on_segment

    async def _on_gap(self, reason: GapReason) -> None:
        log.info("канал %s: пропуск (%s)", self.channel["slug"], reason)
