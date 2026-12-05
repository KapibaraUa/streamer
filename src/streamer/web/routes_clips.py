"""API клипов и редактора: список, статус, медиа, волна, карта времени, проект,
снимок композиции, постановка превью/экспорта/прокси. STT — этап 4.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError

from streamer.assets.library import AssetError
from streamer.db import repo
from streamer.edl.schema import Project
from streamer.render import ffmpeg
from streamer.render.service import RenderError, RenderService, SnapshotCancelled
from streamer.timebase import TimeMap
from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import ClipOut, ClipPatch, JobRef, ProjectIn, ProjectOut, SnapshotIn

router = APIRouter(prefix="/api/clips")

MEDIA_NAMES = {"source.mp4", "proxy.mp4", "preview.mp4"}


async def _clip(ctx: AppContext, clip_id: str) -> dict[str, Any]:
    c = await ctx.db.run(repo.clips_get, clip_id)
    if c is None:
        raise AppError(404, "not_found", "Клип не найден")
    return c


def _render(ctx: AppContext) -> RenderService:
    if ctx.render is None:
        raise AppError(503, "internal", "Рендер не запущен")
    return ctx.render


def _timemap(ctx: AppContext, clip_id: str) -> TimeMap:
    return TimeMap.from_json(json.loads(_file(ctx, clip_id, "timemap.json")
                                        .read_text(encoding="utf-8")))


def _check(ctx: AppContext, clip: dict[str, Any], project: Project) -> None:
    if project.source.clip_id != clip["id"]:
        raise AppError(422, "validation", "Проект относится к другому клипу")
    try:
        project.check_against_clip(width=clip["width"], height=clip["height"],
                                   duration_ms=_timemap(ctx, clip["id"]).duration_ms)
    except ValueError as e:
        raise AppError(422, "validation", str(e)) from e


def _file(ctx: AppContext, clip_id: str, name: str) -> Path:
    p = ctx.clips_root / clip_id / name
    if not p.is_file():
        raise AppError(404, "not_found", f"Нет файла {name}")
    return p


@router.get("", response_model=list[ClipOut])
async def list_clips(status: str | None = None,
                     ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    statuses = [s for s in (status or "").split(",") if s]
    return await ctx.db.run(repo.clips_list, statuses or None)


@router.get("/{clip_id}", response_model=ClipOut)
async def get_clip(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return await _clip(ctx, clip_id)


@router.patch("/{clip_id}", response_model=ClipOut)
async def patch_clip(clip_id: str, body: ClipPatch,
                     ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    await _clip(ctx, clip_id)
    fields: dict[str, Any] = {"status": body.status}
    if body.status == "opened":
        fields["expires_at"] = None
    await ctx.db.run(repo.clips_update, clip_id, **fields)
    clip = await _clip(ctx, clip_id)
    ctx.bus.publish("clip_updated", {"clip": clip})
    return clip


@router.delete("/{clip_id}")
async def delete_clip(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    await _clip(ctx, clip_id)
    if ctx.jobs is not None:
        await ctx.jobs.cancel_clip(clip_id, {"preview", "proxy", "export", "stt"})
    await ctx.db.run(repo.clips_delete, clip_id)
    await asyncio.to_thread(shutil.rmtree, ctx.clips_root / clip_id, True)
    return {"ok": True}


@router.get("/{clip_id}/media/{name}")
async def media(clip_id: str, name: str, ctx: AppContext = Depends(get_ctx)) -> FileResponse:
    if name not in MEDIA_NAMES:
        raise AppError(404, "not_found", "Нет такого файла")
    return FileResponse(_file(ctx, clip_id, name), media_type="video/mp4")  # с HTTP Range


@router.get("/{clip_id}/waveform")
async def waveform(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> FileResponse:
    return FileResponse(_file(ctx, clip_id, "waveform.json"), media_type="application/json")


@router.get("/{clip_id}/timemap")
async def timemap(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> FileResponse:
    return FileResponse(_file(ctx, clip_id, "timemap.json"), media_type="application/json")


@router.get("/{clip_id}/project", response_model=ProjectOut)
async def get_project(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    clip = await _clip(ctx, clip_id)
    data = json.loads(_file(ctx, clip_id, "project.json").read_text(encoding="utf-8"))
    return {"revision": clip["revision"], "project": data}


@router.put("/{clip_id}/project", response_model=ProjectOut)
async def put_project(clip_id: str, body: ProjectIn,
                      ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    clip = await _clip(ctx, clip_id)
    path = _file(ctx, clip_id, "project.json")
    project = body.project
    _check(ctx, clip, project)
    try:
        old = Project.model_validate_json(path.read_text(encoding="utf-8"))
        cues_changed = old.subtitles.cues != project.subtitles.cues
    except ValidationError:
        cues_changed = True
    tmp = path.with_name("project.json.tmp")
    tmp.write_text(project.model_dump_json(indent=1), encoding="utf-8")
    revision = await ctx.db.run(repo.clips_bump_revision, clip_id, body.revision, cues_changed)
    if revision is None:
        tmp.unlink(missing_ok=True)
        raise AppError(409, "stale", "Проект изменён в другой вкладке")
    os.replace(tmp, path)
    if ctx.render is not None:
        await ctx.render.cancel_edits(clip_id)  # превью по старому проекту не нужно
    return {"revision": revision, "project": project.model_dump()}


@router.post("/{clip_id}/snapshot")
async def snapshot(clip_id: str, body: SnapshotIn,
                   ctx: AppContext = Depends(get_ctx)) -> Response:
    """JPEG композиции в точке `t_ms` (время клипа); проект проверяется, но не сохраняется."""
    clip = await _clip(ctx, clip_id)
    _check(ctx, clip, body.project)
    try:
        jpeg = await _render(ctx).snapshot(clip_id, body.project, body.t_ms)
    except SnapshotCancelled as e:
        raise AppError(409, "cancelled", "Снимок заменён более новым") from e
    except AssetError as e:
        raise AppError(422, e.code, e.message) from e
    except TimeoutError as e:
        raise AppError(504, "timeout", "Снимок не успел построиться") from e
    except ffmpeg.FfmpegError as e:
        raise AppError(500, "render_failed", str(e)[-500:]) from e
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def _submit(ctx: AppContext, clip_id: str, kind: str) -> dict[str, str]:
    await _clip(ctx, clip_id)
    try:
        return {"job_id": await _render(ctx).submit(kind, clip_id)}
    except RenderError as e:
        raise AppError(404 if e.code == "not_found" else 422, e.code, e.message) from e
    except (OSError, ValidationError) as e:
        raise AppError(422, "validation", "Сохранённый проект не читается") from e


@router.post("/{clip_id}/preview", response_model=JobRef)
async def preview(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, str]:
    return await _submit(ctx, clip_id, "preview")


@router.post("/{clip_id}/export", response_model=JobRef)
async def export(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, str]:
    return await _submit(ctx, clip_id, "export")


@router.post("/{clip_id}/proxy", response_model=JobRef)
async def proxy(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, str]:
    return await _submit(ctx, clip_id, "proxy")
