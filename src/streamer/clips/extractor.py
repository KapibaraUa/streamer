"""Извлечение клипа из буфера в `clips/<clip_id>/source.mp4`.

Шаги (план, пункт 28): проверка диска → жёсткие ссылки (или копии) сегментов окна в
`segments/` → обрезка окна до участка с одинаковыми кодеком и разрешением → склейка
`concat -c copy` → `timemap.json` → свойства в `clips` → удаление `segments/` →
`waveform.json` → начальный `project.json` (с шаблоном по умолчанию).
STT ставится в очередь на этапе 4.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from streamer import paths
from streamer.capture.buffer import Buffer
from streamer.clips import retention
from streamer.config import Settings
from streamer.db import Database, repo
from streamer.edl.schema import Template, default_project
from streamer.events import EventBus
from streamer.logging_setup import log_event
from streamer.render import ffmpeg
from streamer.render.ffmpeg import ProbeInfo
from streamer.timebase import CONTINUITY_TOLERANCE_MS, TimeMap

log = logging.getLogger(__name__)

WAVEFORM_RATE = 8000
WAVEFORM_STEP_MS = 20
CANDIDATE_TTL_MS_PER_H = 3_600_000


class ExtractError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Seg:
    row: dict[str, Any]
    file: Path                    # копия в `segments/`
    init: Path | None             # копия init-сегмента (fMP4)

    @property
    def stream_ms(self) -> int:
        return int(self.row["stream_ms"])

    @property
    def duration_ms(self) -> int:
        return int(self.row["duration_ms"])

    @property
    def gap_before(self) -> str | None:
        g = self.row["gap_before"]
        return str(g) if g else None


@dataclass
class _Run:
    """Сегменты одного потока без смены параметров (сессия, init, discontinuity)."""

    segs: list[_Seg] = field(default_factory=list)
    info: ProbeInfo | None = None


Probe = Callable[[Path], Awaitable[ProbeInfo]]
TemplateFn = Callable[[], Awaitable[Template | None]]


def _link_or_copy(src: Path, dst: Path, link: bool) -> None:
    if link:
        try:
            os.link(src, dst)
            return
        except OSError:
            pass
    shutil.copyfile(src, dst)


def _concat_escape(name: str) -> str:
    return name.replace("\\", "/").replace("'", "'\\''")


class Extractor:
    def __init__(self, db: Database, buffer: Buffer, bus: EventBus,
                 settings: Callable[[], Settings], *, clips_root: Path | None = None,
                 data_root: Path | None = None, probe: Probe = ffmpeg.probe,
                 template: TemplateFn | None = None) -> None:
        self.db = db
        self._template = template
        self.buffer = buffer
        self.bus = bus
        self._settings = settings
        self.clips_root = clips_root or paths.clips_dir()
        self.data_root = data_root or paths.data_dir()
        self._probe = probe

    def clip_dir(self, clip_id: str) -> Path:
        return self.clips_root / clip_id

    async def create(self, channel_id: int, kind: str, start_ms: int, end_ms: int,
                     reasons: list[Any] | None = None, anchor_ms: int | None = None) -> str:
        t0 = time.monotonic()
        channel = await self.db.run(repo.channels_get, channel_id)
        if channel is None:
            raise ExtractError("not_found", "Канал не найден")
        settings = self._settings()
        state = await retention.disk_state(self.db, settings, self.data_root)
        if not state.allows(kind):
            self.bus.publish("disk_warning", {"used_bytes": state.used_bytes,
                                              "limit_bytes": state.limit_bytes,
                                              "free_bytes": state.free_bytes})
            raise ExtractError("disk_limit", "Достигнут лимит диска")

        clip_id = str(uuid.uuid4())
        cdir = self.clip_dir(clip_id)
        seg_dir = cdir / "segments"
        seg_dir.mkdir(parents=True)
        try:
            segs = await self._link_segments(channel_id, start_ms, end_ms, seg_dir)
            if not segs:
                raise ExtractError("buffer_short", "В буфере нет сегментов этого окна")
            runs = await self._probe_runs(segs, seg_dir)
            chosen = self._choose(runs, anchor_ms)
            selected = [s for r in chosen for s in r.segs]
            approx = await self.db.run(repo.sessions_time_approx,
                                       sorted({int(s.row["session_id"]) for s in selected}))
            timemap = TimeMap.from_segments(selected, time_approx=approx)
            await self._concat(chosen, cdir, seg_dir)
            info = await self._probe(cdir / "source.mp4")
            await asyncio.to_thread(shutil.rmtree, seg_dir, True)
            (cdir / "timemap.json").write_text(json.dumps(timemap.to_json()), encoding="utf-8")
            await self._waveform(cdir, timemap.duration_ms)
            duration = min(timemap.duration_ms, info.duration_ms or timemap.duration_ms)
            project = default_project(clip_id, width=info.width or 1920,
                                      height=info.height or 1080, duration_ms=duration,
                                      fps=info.fps)
            tpl = await self._template() if self._template is not None else None
            if tpl is not None:
                project = tpl.apply_to(project)
            (cdir / "project.json").write_text(project.model_dump_json(indent=1),
                                               encoding="utf-8")
            size = sum(p.stat().st_size for p in cdir.rglob("*") if p.is_file())
            status = "candidate" if kind == "auto" else "opened"
            expires = (int(time.time() * 1000) + settings.candidate_ttl_h * CANDIDATE_TTL_MS_PER_H
                       if kind == "auto" else None)
            await self.db.run(
                repo.clips_insert, clip_id=clip_id, channel_id=channel_id,
                channel_name=channel["display_name"], kind=kind, status=status,
                window_start_ms=timemap.clip_to_stream(0),
                window_end_ms=timemap.clip_to_stream(timemap.duration_ms),
                reasons=reasons or [], codec=info.codec, width=info.width, height=info.height,
                sample_rate=info.sample_rate, bytes_=size, expires_at=expires)
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, cdir, True)
            raise
        log_event("source_ready", clip_id=clip_id, channel_id=channel_id, kind=kind,
                  duration_ms=timemap.duration_ms, gaps=len(timemap.gaps),
                  elapsed_ms=round((time.monotonic() - t0) * 1000))
        clip = await self.db.run(repo.clips_get, clip_id)
        self.bus.publish("candidate_created" if kind == "auto" else "clip_updated",
                         {"clip": clip})
        return clip_id

    # --- шаги ---

    async def _link_segments(self, channel_id: int, start_ms: int, end_ms: int,
                             seg_dir: Path) -> list[_Seg]:
        link = paths.same_volume(self.buffer.root, seg_dir)
        async with self.buffer.lock(channel_id):
            rows = await self.db.run(repo.segments_in_window, channel_id, start_ms, end_ms)

            def work() -> list[_Seg]:
                out: list[_Seg] = []
                inits: dict[str, Path] = {}
                for r in rows:
                    src = Path(r["path"])
                    if not src.exists():
                        continue
                    init = None
                    if r["init_path"]:
                        ip = Path(r["init_path"])
                        if r["init_path"] not in inits:
                            if not ip.exists():
                                continue
                            inits[r["init_path"]] = seg_dir / ip.name
                            _link_or_copy(ip, inits[r["init_path"]], link)
                        init = inits[r["init_path"]]
                    dst = seg_dir / src.name
                    _link_or_copy(src, dst, link)
                    out.append(_Seg(r, dst, init))
                return out

            return await asyncio.to_thread(work)

    async def _probe_runs(self, segs: list[_Seg], seg_dir: Path) -> list[_Run]:
        runs: list[_Run] = []
        prev: _Seg | None = None
        for s in segs:
            new_run = (prev is None or s.row["session_id"] != prev.row["session_id"]
                       or s.init != prev.init or bool(s.row["discontinuity"])
                       or s.file.suffix != prev.file.suffix)
            if new_run:
                runs.append(_Run())
            runs[-1].segs.append(s)
            prev = s
        for i, r in enumerate(runs):
            first = r.segs[0]
            target = first.file
            if first.init is not None:
                target = seg_dir / f"probe_{i}.mp4"
                await asyncio.to_thread(_join, [first.init, first.file], target)
            r.info = await self._probe(target)
        return runs

    @staticmethod
    def _choose(runs: list[_Run], anchor_ms: int | None) -> list[_Run]:
        """Соседние участки с одинаковыми кодеком и разрешением; берётся тот, где якорь."""
        groups: list[list[_Run]] = []
        for r in runs:
            assert r.info is not None
            key = (r.info.video_key, r.segs[0].init is not None)
            if groups and groups[-1][0].info is not None and (
                    (groups[-1][0].info.video_key, groups[-1][0].segs[0].init is not None) == key):
                groups[-1].append(r)
            else:
                groups.append([r])
        if anchor_ms is None:
            return groups[-1]
        for g in groups:
            if any(s.stream_ms <= anchor_ms < s.stream_ms + s.duration_ms
                   for r in g for s in r.segs):
                return g
        return min(groups, key=lambda g: min(abs(s.stream_ms - anchor_ms)
                                             for r in g for s in r.segs))

    async def _concat(self, chosen: list[_Run], cdir: Path, seg_dir: Path) -> None:
        """TS: каждый сегмент — отдельная запись списка. fMP4: init + подряд идущие сегменты
        без пропусков склеиваются в один файл."""
        entries: list[tuple[str, int]] = []
        part_no = 0
        for r in chosen:
            if r.segs[0].init is None:
                entries += [(f"segments/{s.file.name}", s.duration_ms) for s in r.segs]
                continue
            part: list[_Seg] = []
            for s in r.segs:
                if part and (s.gap_before is not None or abs(
                        s.stream_ms - (part[-1].stream_ms + part[-1].duration_ms))
                        > CONTINUITY_TOLERANCE_MS):
                    entries.append(await self._fmp4_part(part, seg_dir, part_no))
                    part_no += 1
                    part = []
                part.append(s)
            if part:
                entries.append(await self._fmp4_part(part, seg_dir, part_no))
                part_no += 1
        lines = ["ffconcat version 1.0"]
        for name, dur in entries:
            lines += [f"file '{_concat_escape(name)}'", f"duration {dur / 1000:.3f}"]
        (cdir / "list.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        await ffmpeg.run([ffmpeg.ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
                          "-f", "concat", "-safe", "0", "-fflags", "+genpts", "-i", "list.txt",
                          "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                          "-movflags", "+faststart", "source.mp4"], cwd=cdir, timeout=180)
        (cdir / "list.txt").unlink(missing_ok=True)

    @staticmethod
    async def _fmp4_part(part: list[_Seg], seg_dir: Path, n: int) -> tuple[str, int]:
        assert part[0].init is not None
        name = f"part_{n}.mp4"
        await asyncio.to_thread(_join, [part[0].init, *(s.file for s in part)], seg_dir / name)
        return f"segments/{name}", sum(s.duration_ms for s in part)

    async def _waveform(self, cdir: Path, duration_ms: int) -> None:
        step = WAVEFORM_RATE * WAVEFORM_STEP_MS // 1000
        try:
            pcm = await ffmpeg.run([ffmpeg.ffmpeg_bin(), "-hide_banner", "-loglevel", "error",
                                    "-i", "source.mp4", "-vn", "-ac", "1",
                                    "-ar", str(WAVEFORM_RATE), "-f", "s16le", "-"],
                                   cwd=cdir, timeout=120)
        except ffmpeg.FfmpegError:
            log.warning("волна: в клипе нет звука или он не читается", exc_info=True)
            pcm = b""
        peaks = waveform_peaks(pcm, step)
        if not peaks:
            peaks = [0] * max(1, duration_ms // WAVEFORM_STEP_MS)
        (cdir / "waveform.json").write_text(
            json.dumps({"step_ms": WAVEFORM_STEP_MS, "peaks": peaks}), encoding="utf-8")


def waveform_peaks(pcm: bytes, step: int) -> list[int]:
    """Максимум модуля по окнам `step` сэмплов, 0..255."""
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.int32)
    if samples.size == 0:
        return []
    pad = (-samples.size) % step
    if pad:
        samples = np.concatenate([samples, np.zeros(pad, dtype=np.int32)])
    peaks = np.abs(samples.reshape(-1, step)).max(axis=1)
    return [int(v) for v in np.minimum(255, (peaks * 255 + 16383) // 32767)]


def _join(parts: list[Path], dst: Path) -> None:
    with open(dst, "wb") as out:
        for p in parts:
            with open(p, "rb") as f:
                shutil.copyfileobj(f, out, 1024 * 1024)
