"""API задач очереди и готовых экспортов."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends

from streamer.db import repo
from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import ExportOut, JobOut

router = APIRouter(prefix="/api")


def _job_out(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row[k] for k in ("id", "kind", "clip_id", "status", "progress", "error",
                               "created_at", "started_at", "finished_at")}
    out["result"] = row["payload"].get("result")
    return out


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(clip_id: str | None = None, active: bool = False,
                    ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    statuses = ["queued", "running"] if active else None
    rows = await ctx.db.run(repo.jobs_list, statuses=statuses, clip_id=clip_id)
    return [_job_out(r) for r in rows]


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    row = await ctx.db.run(repo.jobs_get, job_id)
    if row is None:
        raise AppError(404, "not_found", "Задача не найдена")
    return _job_out(row)


@router.delete("/jobs/{job_id}")
async def cancel_job(job_id: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    if await ctx.db.run(repo.jobs_get, job_id) is None:
        raise AppError(404, "not_found", "Задача не найдена")
    ok = await ctx.jobs.cancel(job_id) if ctx.jobs is not None else False
    return {"ok": ok}


@router.get("/clips/{clip_id}/exports", response_model=list[ExportOut])
async def clip_exports(clip_id: str, ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    return await ctx.db.run(repo.exports_of_clip, clip_id)


@router.post("/exports/{export_id}/reveal")
async def reveal(export_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    """Открыть Проводник с выделенным файлом экспорта (путь — только из базы)."""
    row = await ctx.db.run(repo.exports_get, export_id)
    if row is None:
        raise AppError(404, "not_found", "Экспорт не найден")
    path = Path(row["path"])
    if not path.is_file():
        raise AppError(404, "not_found", "Файл экспорта удалён или перемещён")
    await asyncio.to_thread(subprocess.Popen, ["explorer.exe", f"/select,{path}"])
    return {"ok": True}
