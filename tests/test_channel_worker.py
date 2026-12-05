from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from streamer.capture import resolver
from streamer.capture.buffer import Buffer
from streamer.capture.channel_worker import ChannelWorker, WorkerDeps
from streamer.capture.errors import Blocked, PlaylistExpired, StreamEnded
from streamer.capture.hls_reader import SegmentMeta
from streamer.capture.manager import CaptureManager
from streamer.config import Settings
from streamer.db import Database, repo
from streamer.events import EventBus

T0 = 1_796_422_724_000


class Stop(BaseException):
    pass


class Harness:
    def __init__(self, db: Database, tmp: Path, results: list[Any],
                 readers: list[Callable[..., Any]], max_sleeps: int = 10) -> None:
        self.results = list(results)
        self.readers = list(readers)
        self.sleeps: list[float] = []
        self.reader_calls: list[dict[str, Any]] = []
        self.states: list[tuple[str, str | None]] = []
        self.max_sleeps = max_sleeps
        self.bus = EventBus()
        self.deps = WorkerDeps(db=db, buffer=Buffer(db, tmp / "buffer"), bus=self.bus,
                               live_poll_s=lambda: 60.0, resolve=self.resolve,
                               reader_factory=self.factory, sleep=self.sleep)

    async def resolve(self, channel: dict[str, Any]) -> resolver.ResolveResult:
        if not self.results:
            raise Stop()
        return self.results.pop(0)  # type: ignore[no-any-return]

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        if len(self.sleeps) >= self.max_sleeps:
            raise Stop()

    def factory(self, url: str, platform: str, on_segment: Any, on_gap: Any,
                initial_gap: str | None, fake_block: bool) -> Any:
        self.reader_calls.append({"url": url, "initial_gap": initial_gap})
        behaviour = self.readers.pop(0)
        return FakeReader(behaviour, on_segment)


class FakeReader:
    def __init__(self, behaviour: Callable[..., Any], on_segment: Any) -> None:
        self.behaviour = behaviour
        self.on_segment = on_segment
        self.segments_written = 0

    async def run(self) -> None:
        await self.behaviour(self)


def raises(exc: Exception, segments: int = 0) -> Callable[..., Any]:
    async def run(r: FakeReader) -> None:
        for i in range(segments):
            await r.on_segment(b"x", SegmentMeta(i, T0 + i * 2000, 2000, False, None, "ts"))
            r.segments_written += 1
        raise exc
    return run


@pytest.fixture
def channel(db: Database) -> dict[str, Any]:
    cid = db.call_sync(repo.channels_insert, platform="kick", slug="abc",
                       url="https://kick.com/abc", display_name="abc")
    ch = db.call_sync(repo.channels_get, cid)
    assert ch is not None
    return ch


async def run_worker(h: Harness, channel: dict[str, Any]) -> ChannelWorker:
    w = ChannelWorker(channel, h.deps)
    async with h.bus.subscribe() as q:
        with pytest.raises(Stop):
            await w._run()
        while not q.empty():
            p = q.get_nowait().payload
            h.states.append((p["state"], p["reason"]))
    return w


LIVE = resolver.Live("https://v/pl.m3u8", "1080p60", kick_chatroom_id=777)
LIVE2 = resolver.Live("https://v/pl2.m3u8", "1080p60")


async def test_blocked_backoff(db: Database, tmp_path: Path, channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [resolver.Blocked("cf")] * 5, [], max_sleeps=5)
    await run_worker(h, channel)
    assert h.sleeps == [60.0, 300.0, 900.0, 900.0, 900.0]
    assert {s for s, _ in h.states} == {"blocked"}


async def test_blocked_from_reader_then_recovers(db: Database, tmp_path: Path,
                                                 channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [LIVE, LIVE, resolver.Offline()],
                [raises(Blocked("cf"), segments=1), raises(StreamEnded())], max_sleeps=2)
    w = await run_worker(h, channel)
    assert h.sleeps == [60.0, 60.0]  # пауза блокировки, затем обычный опрос
    assert [s for s, _ in h.states] == ["live", "blocked", "live", "offline", "offline"]
    assert w.status.session_id is None
    # Kick: ID чат-комнаты сохранён при переходе в live.
    assert (await db.run(repo.channels_get, channel["id"]))["kick_chatroom_id"] == 777


async def test_three_expired_go_offline(db: Database, tmp_path: Path,
                                        channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [LIVE, LIVE2, LIVE2],
                [raises(PlaylistExpired("410"))] * 3, max_sleeps=1)
    await run_worker(h, channel)
    assert [c["initial_gap"] for c in h.reader_calls] == [None, "reconnect", "reconnect"]
    assert [c["url"] for c in h.reader_calls] == [LIVE.playlist_url, LIVE2.playlist_url,
                                                  LIVE2.playlist_url]
    assert h.states[-1] == ("offline", "ссылка на плейлист не работает")
    assert "reconnecting" in [s for s, _ in h.states]


async def test_expired_counter_resets_after_segments(db: Database, tmp_path: Path,
                                                     channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [LIVE, LIVE2, LIVE2, LIVE2],
                [raises(PlaylistExpired("a")), raises(PlaylistExpired("b"), segments=1),
                 raises(PlaylistExpired("c")), raises(StreamEnded())], max_sleeps=1)
    await run_worker(h, channel)
    assert len(h.reader_calls) == 4  # после записанных сегментов счёт начался заново


async def test_each_reader_opens_new_session(db: Database, tmp_path: Path,
                                             channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [LIVE, LIVE2],
                [raises(PlaylistExpired("x"), segments=2), raises(StreamEnded(), segments=1)],
                max_sleeps=1)
    await run_worker(h, channel)
    rows = await db.run(repo.segments_in_window, channel["id"], 0, 2**62)
    sessions = sorted({r["session_id"] for r in rows})
    assert len(sessions) == 2
    ended = await db.run(lambda c: c.execute(
        "SELECT COUNT(*) FROM capture_sessions WHERE ended_at IS NOT NULL").fetchone()[0])
    assert ended == 2


async def test_error_result_is_offline(db: Database, tmp_path: Path,
                                       channel: dict[str, Any]) -> None:
    h = Harness(db, tmp_path, [resolver.Error("boom")], [], max_sleeps=1)
    await run_worker(h, channel)
    assert h.states == [("offline", "boom")]
    assert h.sleeps == [60.0]


async def test_manager_pause_resume_and_trim(db: Database, tmp_path: Path,
                                             channel: dict[str, Any]) -> None:
    gate = asyncio.Event()

    async def hang(r: FakeReader) -> None:
        await r.on_segment(b"x", SegmentMeta(1, T0, 2000, False, None, "ts"))
        await gate.wait()
        raise StreamEnded()

    h = Harness(db, tmp_path, [LIVE] * 3, [hang, hang], max_sleeps=100)
    settings = Settings(buffer_window_min=2)
    m = CaptureManager(h.deps, lambda: settings)
    await m.start()
    await asyncio.sleep(0.05)
    assert m.status(channel["id"])["state"] == "live"  # type: ignore[index]
    assert m.is_recording()

    await m.pause_all()
    st = m.status(channel["id"])
    assert st is not None and (st["state"], st["reason"]) == ("disabled", "пауза")
    await m.resume_all()
    await asyncio.sleep(0.05)
    assert m.status(channel["id"])["state"] == "live"  # type: ignore[index]

    # Закрытая сессия старше окна удаляется вместе с сегментами.
    first_session = 1
    assert await m.trim_once(now_ms=10**15) >= 1
    assert await db.run(repo.sessions_channel, first_session) is None
    await m.stop()
