"""WebSocket `/ws`: события шины в JSON `{type, payload}`."""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from streamer.web.app import AppContext

router = APIRouter()


@router.websocket("/ws")
async def events_ws(websocket: WebSocket) -> None:
    ctx: AppContext = websocket.app.state.ctx
    await websocket.accept()
    async with ctx.bus.subscribe() as queue:
        for status in ctx.channel_statuses():
            await websocket.send_json({"type": "channel_status", "payload": status})

        async def forward() -> None:
            while True:
                event = await queue.get()
                await websocket.send_json(event.to_json())

        async def wait_close() -> None:
            with contextlib.suppress(WebSocketDisconnect):
                while True:
                    await websocket.receive_text()  # клиент ничего не шлёт; ждём закрытия

        tasks = [asyncio.create_task(forward()), asyncio.create_task(wait_close())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                    await t
