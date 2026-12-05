"""Рендер клипа: снимок композиции, превью 540x960, экспорт 1080x1920, разовый прокси.

Каждый запуск `ffmpeg` идёт в своей папке `clips/<id>/render/<метка>/` (там `subs.ass`
и `fonts/`), папка удаляется после завершения. Превью и экспорт рендерят сохранённый
`project.json`; снимок — присланный проект без сохранения.

Снимки идут мимо очереди (до двух одновременно); новый снимок клипа отменяет текущий.
Превью, прокси и экспорт — задачи `JobQueue` (один слот кодирования видео).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import re
import secrets
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from streamer import paths
from streamer.assets.library import AssetLibrary
from streamer.config import Settings
from streamer.db import Database, repo
from streamer.edl.ass import build_ass, missing_glyphs
from streamer.edl.compiler import (
    ASS_NAME,
    FONTS_DIR,
    Export,
    Inputs,
    Mode,
    Preview,
    Snapshot,
    UniqValues,
    compile_args,
    encoder_args,
)
from streamer.edl.schema import Project
from streamer.events import EventBus
from streamer.render import encoders, ffmpeg
from streamer.render.jobs import Job, JobContext, JobQueue

log = logging.getLogger(__name__)

SYSTEM_FONT = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arialbd.ttf"
SNAPSHOT_SLOTS = 2
SNAPSHOT_TIMEOUT_S = 30.0
SAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")


class SnapshotCancelled(Exception):
    """Снимок отменён более новым запросом того же клипа."""


class RenderError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def export_name(channel: str, clip_id: str, when: datetime, existing: Callable[[str], bool]) -> str:
    """`<канал>_<дата>_<время>_<короткий id>.mp4`, при совпадении — `-2`, `-3`…"""
    base = (f"{SAFE_NAME.sub('_', channel or 'clip')[:40]}_{when:%Y-%m-%d}_{when:%H-%M-%S}_"
            f"{clip_id.replace('-', '')[:6]}")
    name, n = f"{base}.mp4", 1
    while existing(name):
        n += 1
        name = f"{base}-{n}.mp4"
    return name


class RenderService:
    def __init__(self, db: Database, bus: EventBus, queue: JobQueue, library: AssetLibrary,
                 settings: Callable[[], Settings], *, clips_root: Path | None = None,
                 system_font: Path = SYSTEM_FONT) -> None:
        self.db = db
        self.bus = bus
        self.queue = queue
        self.library = library
        self._settings = settings
        self.clips_root = clips_root or paths.clips_dir()
        self.system_font = system_font
        self._snap_sem = asyncio.Semaphore(SNAPSHOT_SLOTS)
        self._snap_tasks: dict[str, asyncio.Task[bytes]] = {}
        queue.register("preview", self._run_preview)
        queue.register("export", self._run_export)
        queue.register("proxy", self._run_proxy)
        queue.register("normalize_asset", library.normalize_runner)

    # --- общее ---

    async def encoder(self) -> str:
        return encoders.choose(self._settings().encoder, await encoders.stored(self.db))

    async def _clip(self, clip_id: str) -> dict[str, Any]:
        clip = await self.db.run(repo.clips_get, clip_id)
        if clip is None:
            raise RenderError("not_found", "Клип не найден")
        return clip

    def _saved_project(self, clip_id: str) -> Project:
        path = self.clips_root / clip_id / "project.json"
        return Project.model_validate_json(path.read_text(encoding="utf-8"))

    def _workdir(self, clip_id: str, tag: str) -> Path:
        return self.clips_root / clip_id / "render" / tag

    @staticmethod
    async def _cleanup(workdir: Path) -> None:
        await asyncio.to_thread(shutil.rmtree, workdir, True)
        with contextlib.suppress(OSError):
            workdir.parent.rmdir()  # `render/`, если других рендеров нет

    async def prepare(self, clip: dict[str, Any], project: Project, workdir: Path,
                      uniq: UniqValues) -> tuple[Inputs, list[str]]:
        """Папка рендера: `subs.ass`, `fonts/`; входы компилятора и предупреждения."""
        (workdir / FONTS_DIR).mkdir(parents=True, exist_ok=True)
        style = project.subtitles.style
        refs = project.asset_refs() - ({style.font} if style.font else set())
        assets = await self.library.resolve(refs)
        src = project.source
        cues = [c for c in project.subtitles.cues
                if min(c.end_ms, src.out_ms) > max(c.start_ms, src.in_ms)]
        warnings: list[str] = []
        if cues:
            font_path, family = await self.library.font_of(style.font)
            if font_path is None and self.system_font.exists():
                font_path = self.system_font
            if font_path is not None:
                await asyncio.to_thread(shutil.copyfile, font_path,
                                        workdir / FONTS_DIR / font_path.name)
                missing = await asyncio.to_thread(missing_glyphs, font_path,
                                                  [c.text for c in cues])
                if missing:
                    warnings.append("В шрифте нет символов: " + "".join(missing[:20]))
            text = build_ass(style, cues, speed=uniq.speed, in_ms=src.in_ms,
                             out_ms=src.out_ms, font_family=family)
            (workdir / ASS_NAME).write_text(text, encoding="utf-8")
        inputs = Inputs(self.clips_root / clip["id"] / "source.mp4",
                        clip["sample_rate"] is not None, clip["sample_rate"], assets,
                        bool(cues))
        return inputs, warnings

    async def _render(self, clip: dict[str, Any], project: Project, mode: Mode, output: Path,
                      *, tag: str, encoder: str, uniq: UniqValues,
                      ctx: JobContext | None = None) -> list[str]:
        workdir = self._workdir(clip["id"], tag)
        try:
            inputs, warnings = await self.prepare(clip, project, workdir, uniq)
            argv = [ffmpeg.ffmpeg_bin(), *compile_args(project, mode, inputs, encoder=encoder,
                                                       uniq=uniq, output=str(output))]
            total = (project.source.out_ms - project.source.in_ms) / 1000 / uniq.speed
            await ffmpeg.run_progress(argv, total_s=0 if isinstance(mode, Snapshot) else total,
                                      on_progress=ctx.progress if ctx else None,
                                      cancel=ctx.cancel if ctx else None, cwd=workdir)
            return warnings
        finally:
            await self._cleanup(workdir)

    # --- снимок ---

    async def snapshot(self, clip_id: str, project: Project, t_ms: int) -> bytes:
        prev = self._snap_tasks.get(clip_id)
        if prev is not None and not prev.done():
            prev.cancel()
        task = asyncio.ensure_future(self._snapshot(clip_id, project, t_ms))
        self._snap_tasks[clip_id] = task
        try:
            return await task
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if task.cancelled() and (me is None or me.cancelling() == 0):
                raise SnapshotCancelled from None
            task.cancel()
            raise
        finally:
            if self._snap_tasks.get(clip_id) is task:
                del self._snap_tasks[clip_id]

    async def _snapshot(self, clip_id: str, project: Project, t_ms: int) -> bytes:
        clip = await self._clip(clip_id)
        async with self._snap_sem:
            tag = f"snap-{uuid.uuid4().hex[:8]}"
            out = self._workdir(clip_id, tag) / "snap.jpg"
            # Файл снимка в папке рендера: читаем до её удаления.
            result: list[bytes] = []

            async def run() -> None:
                workdir = self._workdir(clip_id, tag)
                try:
                    inputs, _ = await self.prepare(clip, project, workdir, UniqValues())
                    argv = [ffmpeg.ffmpeg_bin(),
                            *compile_args(project, Snapshot(t_ms), inputs, output=out.name)]
                    await ffmpeg.run_progress(argv, total_s=0, cwd=workdir)
                    result.append(out.read_bytes())
                finally:
                    await self._cleanup(workdir)

            await asyncio.wait_for(run(), SNAPSHOT_TIMEOUT_S)
            return result[0]

    # --- задачи очереди ---

    async def submit(self, kind: str, clip_id: str) -> str:
        clip = await self._clip(clip_id)
        if kind == "preview":
            await self.queue.cancel_clip(clip_id, {"preview"})  # нужен только последний
        if kind == "proxy":
            await self.db.run(repo.clips_update, clip_id, needs_proxy=1)
        if kind in ("preview", "export"):
            self._saved_project(clip["id"])  # проект должен читаться до постановки
        return await self.queue.submit(kind, clip_id, {})

    async def cancel_edits(self, clip_id: str) -> None:
        """Правка проекта: превью клипа устарело."""
        await self.queue.cancel_clip(clip_id, {"preview"})

    async def _run_preview(self, job: Job, ctx: JobContext) -> dict[str, Any]:
        assert job.clip_id is not None
        clip = await self._clip(job.clip_id)
        project = self._saved_project(job.clip_id)
        cdir = self.clips_root / job.clip_id
        tmp = cdir / "preview.part.mp4"
        try:
            warnings = await self._render(clip, project, Preview(), tmp, tag=job.id[:8],
                                          encoder=await self.encoder(), uniq=UniqValues(),
                                          ctx=ctx)
            tmp.replace(cdir / "preview.mp4")
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return {"media": "preview.mp4", "version": int(time.time() * 1000),
                "warnings": warnings}

    async def _run_export(self, job: Job, ctx: JobContext) -> dict[str, Any]:
        assert job.clip_id is not None
        clip = await self._clip(job.clip_id)
        project = self._saved_project(job.clip_id)
        out_dir = paths.exports_dir(self._settings().exports_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        name = export_name(clip["channel_name"], clip["id"], datetime.now(),
                           lambda n: (out_dir / n).exists())
        final = out_dir / name
        tmp = out_dir / (name[:-4] + ".part.mp4")
        seed = secrets.randbits(31)
        uniq = UniqValues()  # профиль уникализации — этап 5
        encoder = await self.encoder()
        try:
            try:
                warnings = await self._render(clip, project, Export(), tmp, tag=job.id[:8],
                                              encoder=encoder, uniq=uniq, ctx=ctx)
            except ffmpeg.FfmpegError as e:
                if encoder == "libx264":
                    raise
                log.warning("экспорт на %s не удался, повтор на libx264: %s", encoder, e)
                encoder = "libx264"
                warnings = await self._render(clip, project, Export(), tmp, tag=job.id[:8],
                                              encoder=encoder, uniq=uniq, ctx=ctx)
                warnings.append("Кодировщик видеокарты не сработал, использован процессор")
            tmp.replace(final)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        export_id = await self.db.run(
            repo.exports_insert, clip_id=clip["id"], path=str(final), encoder=encoder,
            seed=seed, uniq_values=dataclasses.asdict(uniq), edl=json.loads(
                project.model_dump_json()))
        await self.db.run(repo.clips_update, clip["id"], status="exported", expires_at=None)
        self.bus.publish("clip_updated", {"clip": await self.db.run(repo.clips_get, clip["id"])})
        return {"export_id": export_id, "path": str(final), "encoder": encoder,
                "warnings": warnings}

    async def _run_proxy(self, job: Job, ctx: JobContext) -> dict[str, Any]:
        assert job.clip_id is not None
        await self._clip(job.clip_id)
        cdir = self.clips_root / job.clip_id
        src = cdir / "source.mp4"
        info = await ffmpeg.probe(src)
        tmp = cdir / "proxy.part.mp4"
        encoder = await self.encoder()
        fps = 30 if info.fps and info.fps <= 31 else 60
        argv = [ffmpeg.ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", "scale=w='min(960,iw)':h='min(540,ih)':"
                       "force_original_aspect_ratio=decrease:force_divisible_by=2",
                *encoder_args(encoder, preview=True, fps=fps), "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(tmp)]
        try:
            await ffmpeg.run_progress(argv, total_s=(info.duration_ms or 1000) / 1000,
                                      on_progress=ctx.progress, cancel=ctx.cancel)
            tmp.replace(cdir / "proxy.mp4")
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return {"media": "proxy.mp4"}
