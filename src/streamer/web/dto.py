"""Контракт API: модели тел запросов и ответов.

Источник для `web/src/api/types.ts`. Модели маршрутов каналов, клипов и
библиотеки добавляются на этапах, где появляются эти маршруты.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

from streamer.config import Settings
from streamer.events import EventType

ErrorCode = Literal[
    "not_found", "channel_offline", "buffer_short", "stale", "cancelled", "validation",
    "disk_limit", "bad_url", "unauthorized", "bad_host", "bad_origin", "internal",
]


class ErrorBody(BaseModel):
    error: str
    message: str


class LoginUrlOut(BaseModel):
    url: str


class SettingsOut(Settings):
    pass


class EventOut(BaseModel):
    type: EventType
    payload: dict[str, Any]


class HealthOut(BaseModel):
    version: str
    dev: bool
