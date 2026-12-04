"""API настроек. Ключ STT, кодировщики, диск и расход появляются на этапах 3–4."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import ValidationError

from streamer import config
from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import SettingsOut

router = APIRouter(prefix="/api")


@router.get("/settings", response_model=SettingsOut)
async def get_settings(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.settings.model_dump()


@router.put("/settings", response_model=SettingsOut)
async def put_settings(patch: dict[str, Any] = Body(...),
                       ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    unknown = set(patch) - set(config.Settings.model_fields)
    if unknown:
        raise AppError(422, "validation", f"Неизвестные настройки: {sorted(unknown)}")
    try:
        ctx.settings = await ctx.db.run(config.save, patch)
    except ValidationError as e:
        details = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}"
                            for err in e.errors())
        raise AppError(422, "validation", details) from e
    return ctx.settings.model_dump()
