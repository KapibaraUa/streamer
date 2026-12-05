from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from streamer import paths
from streamer.capture.buffer import Buffer
from streamer.capture.hls_reader import SegmentMeta, parse_media_playlist
from streamer.clips import extractor as extractor_mod
from streamer.clips.extractor import ExtractError, Extractor, waveform_peaks
from streamer.config import Settings
from streamer.db import Database, repo
from streamer.edl.schema import Project
from streamer.events import EventBus
from streamer.render import ffmpeg
from streamer.timebase import TimeMap

pytestmark = pytest.mark.ffmpeg

T0 = 1_796_422_724_000


class Env:
    def __init__(self, db: Database, tmp: Path, settings: Settings | None = None) -> None:
        self.db = db
        self.bus = EventBus()
        self.buffer = Buffer(db, tmp / "buffer")
        self.settings = settings or Settings()
        self.ex = Extractor(db, self.buffer, self.bus, lambda: self.settings,
                            clips_root=tmp / "clips", data_root=tmp)
        self.channel_id = db.call_sync(repo.channels_insert, platform="twitch", slug="abc",
                                       url="https://twitch.tv/abc", display_name="ABC")

    async def feed(self, playlist: Path, *, start_ms: int = T0, skip: set[int] | None = None,
                   gap: str = "ad", session_id: int | None = None,
                   discontinuity_first: bool = False, seq_offset: int = 0) -> int:
        """Записать сегменты плейлиста в буфер. Пропущенные индексы — пропуск `gap`."""
        pl = parse_media_playlist(playlist.read_text(encoding="utf-8"), playlist.as_uri())
        sid = session_id or await self.buffer.open_session(self.channel_id)
        t = start_ms
        pending = None
        init_done = False
        for i, s in enumerate(pl.segments):
            if skip and i in skip:
                pending, t = gap, t + s.duration_ms
                continue
            name = s.uri.rsplit("/", 1)[-1]
            init = None
            if s.init_uri and not init_done:
                init, init_done = (playlist.parent / "init.mp4").read_bytes(), True
            meta = SegmentMeta(media_seq=seq_offset + i, stream_ms=t, duration_ms=s.duration_ms,
                               discontinuity=discontinuity_first and i == 0,
                               gap_before=pending, ext="m4s" if s.init_uri else "ts",  # type: ignore[arg-type]
                               init_data=init)
            await self.buffer.write_segment(self.channel_id, sid, (playlist.parent / name)
                                            .read_bytes(), meta)
            pending, t = None, t + s.duration_ms
        return sid

    async def clip(self, clip_id: str) -> dict[str, Any]:
        c = await self.db.run(repo.clips_get, clip_id)
        assert c is not None
        return c


@pytest.fixture
def env(db: Database, tmp_path: Path) -> Env:
    return Env(db, tmp_path)


def load(env: Env, clip_id: str, name: str) -> Any:
    return json.loads((env.ex.clip_dir(clip_id) / name).read_text(encoding="utf-8"))


async def test_manual_ts_clip(env: Env, hls_media: dict[str, Path]) -> None:
    await env.feed(hls_media["ts"])
    async with env.bus.subscribe() as q:
        clip_id = await env.ex.create(env.channel_id, "manual", T0, T0 + 60_000)
        assert q.get_nowait().type == "clip_updated"
    cdir = env.ex.clip_dir(clip_id)
    assert (cdir / "source.mp4").exists()
    assert not (cdir / "segments").exists()
    tm = TimeMap.from_json(load(env, clip_id, "timemap.json"))
    assert len(tm.pieces) == 1 and tm.pieces[0].stream_ms == T0
    assert abs(tm.duration_ms - 12_000) <= 100
    info = await ffmpeg.probe(cdir / "source.mp4")
    assert info.codec == "h264" and (info.width, info.height) == (320, 180)
    assert info.sample_rate == 48000
    assert abs((info.duration_ms or 0) - tm.duration_ms) <= 150
    wf = load(env, clip_id, "waveform.json")
    assert wf["step_ms"] == 20 and abs(len(wf["peaks"]) - 600) <= 10
    assert max(wf["peaks"]) > 20  # sine из lavfi — амплитуда 1/8
    project = Project.model_validate(load(env, clip_id, "project.json"))
    assert project.source.in_ms == 0 and project.source.out_ms <= tm.duration_ms
    assert (project.source.crop.w, project.source.crop.h) == (320, 180)
    assert project.canvas.fps == 30
    row = await env.clip(clip_id)
    assert (row["status"], row["kind"], row["codec"], row["width"]) == ("opened", "manual",
                                                                         "h264", 320)
    assert row["window_start_ms"] == T0 and row["expires_at"] is None and row["bytes"] > 0


async def test_fmp4_clip(env: Env, hls_media: dict[str, Path]) -> None:
    await env.feed(hls_media["fmp4"])
    clip_id = await env.ex.create(env.channel_id, "auto", T0, T0 + 60_000, ["chat"],
                                  anchor_ms=T0 + 3000)
    info = await ffmpeg.probe(env.ex.clip_dir(clip_id) / "source.mp4")
    assert info.codec == "h264" and abs((info.duration_ms or 0) - 8000) <= 150
    row = await env.clip(clip_id)
    assert row["status"] == "candidate" and row["expires_at"] is not None
    assert row["reasons"] == ["chat"]


@pytest.mark.parametrize("media", ["ts", "fmp4"])
async def test_gap_inside_clip(env: Env, hls_media: dict[str, Path], media: str) -> None:
    await env.feed(hls_media[media], skip={3, 4})
    clip_id = await env.ex.create(env.channel_id, "manual", T0, T0 + 60_000)
    tm = TimeMap.from_json(load(env, clip_id, "timemap.json"))
    assert len(tm.pieces) == 2 and [g.reason for g in tm.gaps] == ["ad"]
    assert tm.gaps[0].stream_ms_to - tm.gaps[0].stream_ms_from == pytest.approx(2000, abs=100)
    info = await ffmpeg.probe(env.ex.clip_dir(clip_id) / "source.mp4")
    assert abs((info.duration_ms or 0) - tm.duration_ms) <= 150  # пропуск не растянул файл


async def test_window_partially_outside_buffer(env: Env, hls_media: dict[str, Path]) -> None:
    await env.feed(hls_media["ts"])
    clip_id = await env.ex.create(env.channel_id, "manual", T0 + 5000, T0 + 300_000)
    tm = TimeMap.from_json(load(env, clip_id, "timemap.json"))
    assert tm.pieces[0].stream_ms == T0 + 5000
    assert abs(tm.duration_ms - 7000) <= 100

    with pytest.raises(ExtractError) as e:
        await env.ex.create(env.channel_id, "manual", T0 - 100_000, T0 - 50_000)
    assert e.value.code == "buffer_short"
    assert not any((env.ex.clips_root).iterdir()) or len(list(env.ex.clips_root.iterdir())) == 1


async def test_cut_on_resolution_change(env: Env, hls_media: dict[str, Path]) -> None:
    sid = await env.feed(hls_media["ts"])
    await env.feed(hls_media["ts_big"], start_ms=T0 + 12_000, session_id=sid,
                   discontinuity_first=True, seq_offset=100)
    manual = await env.ex.create(env.channel_id, "manual", T0, T0 + 60_000)
    row = await env.clip(manual)
    assert (row["width"], row["height"]) == (640, 360)  # участок с правой границей
    assert row["window_start_ms"] == T0 + 12_000

    auto = await env.ex.create(env.channel_id, "auto", T0, T0 + 60_000, anchor_ms=T0 + 2000)
    row = await env.clip(auto)
    assert (row["width"], row["height"]) == (320, 180)  # участок с первым сигналом
    assert row["window_end_ms"] == pytest.approx(T0 + 12_000, abs=100)


async def test_copy_when_other_volume(env: Env, hls_media: dict[str, Path],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    await env.feed(hls_media["ts"])
    monkeypatch.setattr(paths, "same_volume", lambda a, b: False)

    def no_link(*a: object) -> None:
        raise AssertionError("os.link не должен вызываться")

    monkeypatch.setattr(os, "link", no_link)
    clip_id = await env.ex.create(env.channel_id, "manual", T0, T0 + 4000)
    assert (env.ex.clip_dir(clip_id) / "source.mp4").exists()


async def test_disk_limit(db: Database, tmp_path: Path, hls_media: dict[str, Path]) -> None:
    env = Env(db, tmp_path, Settings(disk_limit_gb=2))
    await env.feed(hls_media["ts"])
    gb = 1024**3
    await db.run(repo.clips_insert, clip_id="big", channel_id=None, channel_name="x",
                 kind="manual", status="opened", window_start_ms=0, window_end_ms=1,
                 reasons=[], codec=None, width=None, height=None, sample_rate=None,
                 bytes_=3 * gb, expires_at=None)
    async with env.bus.subscribe() as q:
        with pytest.raises(ExtractError) as e:
            await env.ex.create(env.channel_id, "auto", T0, T0 + 4000)
        assert e.value.code == "disk_limit"
        assert q.get_nowait().type == "disk_warning"
    # Ручной захват работает ещё 2 ГБ сверх лимита.
    assert await env.ex.create(env.channel_id, "manual", T0, T0 + 4000)
    await db.run(repo.clips_update, "big", bytes=5 * gb)
    with pytest.raises(ExtractError):
        await env.ex.create(env.channel_id, "manual", T0, T0 + 4000)


async def test_failure_cleans_clip_dir(env: Env, hls_media: dict[str, Path],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    await env.feed(hls_media["ts"])

    async def broken(*a: Any, **kw: Any) -> bytes:
        raise ffmpeg.FfmpegError("boom")

    monkeypatch.setattr(extractor_mod.ffmpeg, "run", broken)
    with pytest.raises(ffmpeg.FfmpegError):
        await env.ex.create(env.channel_id, "manual", T0, T0 + 4000)
    assert list(env.ex.clips_root.iterdir()) == []
    assert await db_clips(env) == []


async def db_clips(env: Env) -> list[dict[str, Any]]:
    return await env.db.run(repo.clips_list)


def test_waveform_peaks() -> None:
    import numpy as np

    pcm = np.array([0, 100, -32768, 5, 32767, 0], dtype="<i2").tobytes()
    assert waveform_peaks(pcm, 3) == [255, 255]
    assert waveform_peaks(b"", 3) == []
    quiet: Callable[[int], bytes] = lambda n: np.full(n, 128, dtype="<i2").tobytes()  # noqa: E731
    assert waveform_peaks(quiet(4), 3) == [1, 1]
