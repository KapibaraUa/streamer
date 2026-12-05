from __future__ import annotations

import os
from pathlib import Path

import pytest

from streamer.capture.buffer import Buffer
from streamer.capture.hls_reader import SegmentMeta
from streamer.db import Database, repo

T0 = 1_796_422_724_000


def meta(seq: int, *, ext: str = "ts", init: bytes | None = None, approx: bool = False,
         gap: str | None = None) -> SegmentMeta:
    return SegmentMeta(media_seq=seq, stream_ms=T0 + seq * 2000, duration_ms=2000,
                       discontinuity=False, gap_before=gap, ext=ext,  # type: ignore[arg-type]
                       init_data=init, time_approx=approx)


@pytest.fixture
def channel_id(db: Database) -> int:
    return db.call_sync(repo.channels_insert, platform="twitch", slug="abc",
                        url="https://twitch.tv/abc", display_name="abc")


@pytest.fixture
def buffer(db: Database, tmp_path: Path) -> Buffer:
    return Buffer(db, tmp_path / "buffer")


async def test_write_and_trim(buffer: Buffer, db: Database, channel_id: int) -> None:
    sid = await buffer.open_session(channel_id)
    written = [await buffer.write_segment(channel_id, sid, b"x" * 10, meta(i)) for i in range(10)]
    assert written[0].path.name == f"{sid}_0.ts" and written[0].path.read_bytes() == b"x" * 10
    assert await buffer.latest_stream_ms(channel_id) == T0 + 20_000
    assert await buffer.used_bytes() == 100

    # Окно 6 с от конца: остаются сегменты, кончающиеся не раньше T0+14000 (7, 8, 9 и 6).
    deleted = await buffer.trim(channel_id, T0 + 20_000, 6000)
    assert deleted == 6
    left = await db.run(repo.segments_in_window, channel_id, 0, 2**62)
    assert [r["media_seq"] for r in left] == [6, 7, 8, 9]
    assert not written[0].path.exists() and written[9].path.exists()


async def test_fmp4_init_and_cleanup(buffer: Buffer, db: Database, channel_id: int) -> None:
    sid = await buffer.open_session(channel_id)
    await buffer.write_segment(channel_id, sid, b"a", meta(0, ext="m4s", init=b"INIT0"))
    await buffer.write_segment(channel_id, sid, b"b", meta(1, ext="m4s"))
    await buffer.write_segment(channel_id, sid, b"c", meta(2, ext="m4s", init=b"INIT1"))
    rows = await db.run(repo.segments_in_window, channel_id, 0, 2**62)
    inits = [Path(r["init_path"]) for r in rows]
    assert [p.name for p in inits] == [f"{sid}_init0.mp4", f"{sid}_init0.mp4", f"{sid}_init1.mp4"]
    assert inits[0].read_bytes() == b"INIT0"

    await buffer.trim(channel_id, T0 + 6000, 1000)  # удаляет 0 и 1 → init0 больше не нужен
    assert not inits[0].exists() and inits[2].exists()

    with pytest.raises(ValueError):
        sid2 = await buffer.open_session(channel_id)
        await buffer.write_segment(channel_id, sid2, b"z", meta(5, ext="m4s"))


async def test_time_approx_marks_session(buffer: Buffer, db: Database, channel_id: int) -> None:
    sid = await buffer.open_session(channel_id)
    await buffer.write_segment(channel_id, sid, b"a", meta(0, approx=True))
    assert await db.run(repo.sessions_time_approx, [sid]) is True


async def test_clip_hardlink_survives_trim(buffer: Buffer, db: Database, channel_id: int,
                                           tmp_path: Path) -> None:
    sid = await buffer.open_session(channel_id)
    seg = await buffer.write_segment(channel_id, sid, b"payload", meta(0))
    clip_copy = tmp_path / "clip_seg.ts"
    os.link(seg.path, clip_copy)
    assert await buffer.trim(channel_id, T0 + 100_000, 1000) == 1
    assert not seg.path.exists()
    assert clip_copy.read_bytes() == b"payload"


async def test_busy_file_stays_for_next_trim(buffer: Buffer, db: Database,
                                             channel_id: int) -> None:
    sid = await buffer.open_session(channel_id)
    seg = await buffer.write_segment(channel_id, sid, b"payload", meta(0))
    with open(seg.path, "rb"):  # Windows: открытый файл не удаляется
        assert await buffer.trim(channel_id, T0 + 100_000, 1000) == 0
    assert len(await db.run(repo.segments_in_window, channel_id, 0, 2**62)) == 1
    assert await buffer.trim(channel_id, T0 + 100_000, 1000) == 1


async def test_drop_session(buffer: Buffer, db: Database, channel_id: int) -> None:
    sid = await buffer.open_session(channel_id)
    seg = await buffer.write_segment(channel_id, sid, b"a", meta(0))
    await buffer.close_session(sid)
    assert await buffer.drop_session(sid, channel_id) == 1
    assert not seg.path.exists()
    assert await db.run(repo.sessions_channel, sid) is None
