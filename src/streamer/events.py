"""Внутренняя шина событий (асинхронная публикация/подписка).

Публикация — из цикла asyncio (`publish`) или из другого потока (`publish_threadsafe`).
У каждого подписчика своя очередь; при переполнении теряются самые старые события.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

log = logging.getLogger(__name__)

EventType = Literal[
    "channel_status", "candidate_created", "clip_updated", "job_progress", "job_done",
    "disk_warning",
]
EVENT_TYPES: tuple[str, ...] = EventType.__args__  # type: ignore[attr-defined]


@dataclass(frozen=True)
class Event:
    type: EventType
    payload: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"type": self.type, "payload": self.payload}


class EventBus:
    def __init__(self, queue_size: int = 1000) -> None:
        self._queue_size = queue_size
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Цикл, в котором живут подписчики (для публикации из других потоков)."""
        self._loop = loop

    def publish(self, type: EventType, payload: dict[str, Any] | None = None) -> None:
        if type not in EVENT_TYPES:
            raise ValueError(f"неизвестный тип события: {type}")
        event = Event(type, payload or {})
        for q in list(self._subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(event)

    def publish_threadsafe(self, type: EventType, payload: dict[str, Any] | None = None) -> None:
        if self._loop is None:
            raise RuntimeError("шина не привязана к циклу")
        self._loop.call_soon_threadsafe(self.publish, type, payload)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[Event]]:
        q: asyncio.Queue[Event] = asyncio.Queue(self._queue_size)
        self._subscribers.add(q)
        try:
            yield q
        finally:
            self._subscribers.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
