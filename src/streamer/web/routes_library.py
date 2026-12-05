"""API библиотеки: ассеты (импорт, список, миниатюры, удаление) и шаблоны.

Пакеты шаблонов (`/api/clippack/*`) — этап 6.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError

from streamer import config, paths
from streamer.assets import builtin
from streamer.assets.library import CHUNK, MAX_BYTES, AssetError, AssetLibrary, to_ref
from streamer.db import repo
from streamer.edl.schema import Template
from streamer.render import ffmpeg
from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import AssetImportOut, AssetOut, TemplateIn, TemplateOut, TemplatePatch

router = APIRouter(prefix="/api")

ICONS = {
    "audio": "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm12-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
    "font": "M4 20 10 4h4l6 16M7 14h10",
}
SHA_LEN = 64


def _lib(ctx: AppContext) -> AssetLibrary:
    if ctx.library is None:
        raise AppError(503, "internal", "Библиотека не запущена")
    return ctx.library


def _asset_error(e: AssetError) -> AppError:
    status = {"not_found": 404, "in_use": 409}.get(e.code, 422)
    return AppError(status, e.code, e.message)


def _asset_out(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "ref": to_ref(row["sha256"])}


def _sha(sha: str) -> str:
    if len(sha) != SHA_LEN or any(c not in "0123456789abcdef" for c in sha):
        raise AppError(404, "not_found", "Ассет не найден")
    return sha


# --- ассеты ---------------------------------------------------------------------------

@router.get("/assets", response_model=list[AssetOut])
async def list_assets(kind: str | None = None,
                      ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [_asset_out(r) for r in await ctx.db.run(repo.assets_list, kind)]


@router.post("/assets", response_model=AssetImportOut)
async def import_asset(file: UploadFile = File(...),
                       ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    lib = _lib(ctx)
    tmp_dir = paths.data_dir() / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"upload-{uuid.uuid4().hex}"
    try:
        size = 0
        with tmp.open("wb") as out:
            while chunk := await file.read(CHUNK):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise AppError(413, "too_large", "Файл больше 2 ГБ")
                out.write(chunk)
        try:
            imported = await lib.import_file(tmp, file.filename or "file")
        except AssetError as e:
            raise _asset_error(e) from e
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return {"asset": _asset_out(imported.asset), "created": imported.created,
            "job_id": imported.job_id}


@router.delete("/assets/{sha}")
async def delete_asset(sha: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    try:
        await _lib(ctx).delete(_sha(sha))
    except AssetError as e:
        raise _asset_error(e) from e
    return {"ok": True}


@router.get("/assets/{sha}/thumb")
async def asset_thumb(sha: str, ctx: AppContext = Depends(get_ctx)) -> Response:
    lib = _lib(ctx)
    try:
        path = await lib.thumb(_sha(sha))
    except AssetError as e:
        raise _asset_error(e) from e
    except (ffmpeg.FfmpegError, TimeoutError) as e:
        raise AppError(422, "bad_media", "Миниатюра не построилась") from e
    if path is not None:
        return FileResponse(path, media_type="image/jpeg")
    row = await ctx.db.run(repo.assets_get, sha)
    icon = ICONS.get(row["kind"] if row else "", ICONS["audio"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="96" '
           f'height="96" fill="none" stroke="#9aa4b2" stroke-width="1.5" '
           f'stroke-linecap="round" stroke-linejoin="round"><path d="{icon}"/></svg>')
    return Response(svg, media_type="image/svg+xml")


# --- шаблоны --------------------------------------------------------------------------

def _validate_template(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return Template.model_validate(body).model_dump()
    except ValidationError as e:
        details = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}"
                            for err in e.errors()[:5])
        raise AppError(422, "validation", details) from e


async def _check_assets(ctx: AppContext, body: dict[str, Any]) -> None:
    """Все ассеты шаблона должны быть в библиотеке."""
    tpl = Template.model_validate(body)
    font = tpl.subtitles.style.font
    try:
        await _lib(ctx).resolve(tpl.asset_refs() - ({font} if font else set()))
        await _lib(ctx).font_of(font)
    except AssetError as e:
        raise _asset_error(e) from e


async def _template_out(ctx: AppContext, row: dict[str, Any]) -> dict[str, Any]:
    default = await ctx.db.run(config.get_internal, builtin.DEFAULT_KEY, builtin.BUILTIN_ID)
    return {**row, "is_default": row["id"] == default}


@router.get("/templates", response_model=list[TemplateOut])
async def list_templates(ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [await _template_out(ctx, r) for r in await ctx.db.run(repo.templates_list)]


@router.post("/templates", response_model=TemplateOut)
async def create_template(body: TemplateIn,
                          ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    data = _validate_template(body.body)
    await _check_assets(ctx, data)
    template_id = str(uuid.uuid4())
    await ctx.db.run(repo.templates_upsert, template_id=template_id, name=body.name.strip(),
                     body=data, origin="local")
    row = await ctx.db.run(repo.templates_get, template_id)
    assert row is not None
    return await _template_out(ctx, row)


@router.put("/templates/{template_id}", response_model=TemplateOut)
async def update_template(template_id: str, body: TemplatePatch,
                          ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    row = await ctx.db.run(repo.templates_get, template_id)
    if row is None:
        raise AppError(404, "not_found", "Шаблон не найден")
    if row["origin"] == "builtin" and (body.name is not None or body.body is not None):
        raise AppError(422, "validation", "Встроенный шаблон не меняется — сохраните копию")
    data = row["body"]
    if body.body is not None:
        data = _validate_template(body.body)
        await _check_assets(ctx, data)
    if body.name is not None or body.body is not None:
        await ctx.db.run(repo.templates_upsert, template_id=template_id,
                         name=(body.name or row["name"]).strip(), body=data, origin=row["origin"])
    if body.make_default:
        await ctx.db.run(config.set_internal, builtin.DEFAULT_KEY, template_id)
    updated = await ctx.db.run(repo.templates_get, template_id)
    assert updated is not None
    return await _template_out(ctx, updated)


@router.delete("/templates/{template_id}")
async def delete_template(template_id: str,
                          ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    row = await ctx.db.run(repo.templates_get, template_id)
    if row is None:
        raise AppError(404, "not_found", "Шаблон не найден")
    if row["origin"] == "builtin":
        raise AppError(422, "validation", "Встроенный шаблон не удаляется")
    await ctx.db.run(repo.templates_delete, template_id)
    if await ctx.db.run(config.get_internal, builtin.DEFAULT_KEY) == template_id:
        await ctx.db.run(config.set_internal, builtin.DEFAULT_KEY, builtin.BUILTIN_ID)
    return {"ok": True}
