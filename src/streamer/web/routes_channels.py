"""API каналов и ручного захвата (G1)."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from streamer.capture.resolver import KickChannel, fetch_kick_channel, parse_channel_url
from streamer.clips.extractor import ExtractError
from streamer.db import repo
from streamer.logging_setup import log_event
from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import ChannelIn, ChannelOut, ChannelPatch, GrabIn, GrabOut

router = APIRouter(prefix="/api")

MIN_GRAB_S = 10
EXTRACT_STATUS = {"disk_limit": 507, "buffer_short": 409, "not_found": 404}


async def _out(ctx: AppContext, ch: dict[str, Any]) -> dict[str, Any]:
    span = await ctx.db.run(repo.segments_span, ch["id"])
    status = ctx.capture.status(ch["id"]) if ctx.capture else None
    return {**ch, "status": status, "buffered_ms": span[1] - span[0] if span else 0}


async def _get(ctx: AppContext, channel_id: int) -> dict[str, Any]:
    ch = await ctx.db.run(repo.channels_get, channel_id)
    if ch is None:
        raise AppError(404, "not_found", "Канал не найден")
    return ch


@router.get("/channels", response_model=list[ChannelOut])
async def list_channels(ctx: AppContext = Depends(get_ctx)) -> list[dict[str, Any]]:
    return [await _out(ctx, ch) for ch in await ctx.db.run(repo.channels_list)]


@router.post("/channels", response_model=ChannelOut)
async def add_channel(body: ChannelIn, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ref = parse_channel_url(body.url)
    if ref is None:
        raise AppError(422, "bad_url", "Нужна ссылка вида twitch.tv/<канал> или kick.com/<канал>")
    display, chatroom = ref.slug, None
    if ref.platform == "kick":
        kc = await fetch_kick_channel(ref.slug)
        if isinstance(kc, KickChannel):
            display, chatroom = kc.display_name or ref.slug, kc.chatroom_id
    try:
        cid = await ctx.db.run(repo.channels_insert, platform=ref.platform, slug=ref.slug,
                               url=ref.url, display_name=display,
                               quality_prefs=body.quality_prefs, language=body.language)
    except sqlite3.IntegrityError as e:
        raise AppError(409, "exists", "Канал уже добавлен") from e
    if chatroom:
        await ctx.db.run(repo.channels_update, cid, kick_chatroom_id=chatroom)
    if ctx.capture:
        await ctx.capture.add(cid)
    return await _out(ctx, await _get(ctx, cid))


@router.patch("/channels/{channel_id}", response_model=ChannelOut)
async def patch_channel(channel_id: int, body: ChannelPatch,
                        ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    await _get(ctx, channel_id)
    fields = body.model_dump(exclude_none=True)
    await ctx.db.run(repo.channels_update, channel_id, **fields)
    if ctx.capture and fields:
        await ctx.capture.refresh(channel_id)
    return await _out(ctx, await _get(ctx, channel_id))


@router.delete("/channels/{channel_id}")
async def delete_channel(channel_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, bool]:
    await _get(ctx, channel_id)
    if ctx.capture:
        await ctx.capture.remove(channel_id)
        await asyncio.to_thread(shutil.rmtree, ctx.capture.buffer.channel_dir(channel_id), True)
    await ctx.db.run(repo.channels_delete, channel_id)
    return {"ok": True}


@router.post("/channels/{channel_id}/grab", response_model=GrabOut)
async def grab(channel_id: int, body: GrabIn, ctx: AppContext = Depends(get_ctx)) -> GrabOut:
    await _get(ctx, channel_id)
    log_event("grab_received", channel_id=channel_id, seconds=body.seconds)
    window_s = ctx.settings.buffer_window_min * 60
    if not MIN_GRAB_S <= body.seconds <= window_s:
        raise AppError(422, "validation", f"Длительность — от {MIN_GRAB_S} до {window_s} с")
    status = ctx.capture.status(channel_id) if ctx.capture else None
    if status is None or status["state"] not in ("live", "reconnecting"):
        raise AppError(409, "channel_offline", "Канал не в эфире")
    span = await ctx.db.run(repo.segments_span, channel_id)
    if span is None or span[1] - span[0] < MIN_GRAB_S * 1000:
        raise AppError(409, "buffer_short", "В буфере меньше 10 секунд")
    start = max(span[1] - body.seconds * 1000, span[0])
    if ctx.extractor is None:
        raise AppError(500, "internal", "Извлечение клипов не запущено")
    try:
        clip_id = await ctx.extractor.create(channel_id, "manual", start, span[1], ["manual"])
    except ExtractError as e:
        raise AppError(EXTRACT_STATUS.get(e.code, 500), e.code, e.message) from e
    return GrabOut(clip_id=clip_id)
