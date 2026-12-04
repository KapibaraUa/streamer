"""Шина событий."""

from __future__ import annotations

import asyncio

import pytest

from streamer.events import EventBus


async def test_publish_reaches_subscribers() -> None:
    bus = EventBus()
    async with bus.subscribe() as a, bus.subscribe() as b:
        bus.publish("job_done", {"id": "j1"})
        assert (await a.get()).payload == {"id": "j1"}
        assert (await b.get()).type == "job_done"
    assert bus.subscriber_count == 0


async def test_overflow_drops_oldest() -> None:
    bus = EventBus(queue_size=2)
    async with bus.subscribe() as q:
        for i in range(3):
            bus.publish("job_progress", {"i": i})
        assert [(await q.get()).payload["i"] for _ in range(2)] == [1, 2]


async def test_publish_threadsafe() -> None:
    bus = EventBus()
    bus.bind(asyncio.get_running_loop())
    async with bus.subscribe() as q:
        await asyncio.to_thread(bus.publish_threadsafe, "disk_warning", {"free_gb": 1})
        assert (await asyncio.wait_for(q.get(), 2)).payload == {"free_gb": 1}


def test_unknown_type_rejected() -> None:
    with pytest.raises(ValueError):
        EventBus().publish("nope", {})  # type: ignore[arg-type]
