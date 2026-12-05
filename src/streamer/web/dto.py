"""Контракт API: модели тел запросов и ответов.

Источник для `web/src/api/types.ts`. Модели STT и пакетов шаблонов добавляются на этапах,
где появляются эти маршруты.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from streamer.config import Settings
from streamer.edl.schema import Project
from streamer.events import EventType

ErrorCode = Literal[
    "not_found", "channel_offline", "buffer_short", "stale", "cancelled", "validation",
    "disk_limit", "bad_url", "unauthorized", "bad_host", "bad_origin", "internal", "exists",
    "in_use", "unsupported", "bad_media", "bad_font", "missing_asset", "invalid", "too_large",
    "empty", "render_failed", "timeout",
]
JobKind = Literal["preview", "proxy", "export", "stt", "normalize_asset"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
AssetKind = Literal["font", "video", "audio", "image"]
ChannelState = Literal["offline", "live", "reconnecting", "blocked", "disabled"]
ClipStatus = Literal["candidate", "opened", "exported", "discarded"]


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


# --- каналы ---

class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChannelIn(_In):
    url: str
    quality_prefs: list[str] | None = Field(None, min_length=1, max_length=8)
    language: str | None = Field(None, max_length=8)


class ChannelPatch(_In):
    display_name: str | None = Field(None, min_length=1, max_length=100)
    quality_prefs: list[str] | None = Field(None, min_length=1, max_length=8)
    language: str | None = Field(None, max_length=8)
    chat_enabled: bool | None = None
    enabled: bool | None = None


class ChannelStatusOut(BaseModel):
    channel_id: int
    state: ChannelState
    reason: str | None
    since: int
    session_id: int | None
    quality: str | None
    retry_at: int | None


class ChannelOut(BaseModel):
    id: int
    platform: Literal["twitch", "kick"]
    slug: str
    url: str
    display_name: str
    quality_prefs: list[str]
    language: str | None
    chat_enabled: bool
    kick_chatroom_id: int | None
    enabled: bool
    created_at: int
    status: ChannelStatusOut | None
    buffered_ms: int


class GrabIn(_In):
    seconds: int


class GrabOut(BaseModel):
    clip_id: str


# --- клипы ---

class ClipOut(BaseModel):
    id: str
    channel_id: int | None
    channel_name: str
    kind: Literal["manual", "auto"]
    status: ClipStatus
    window_start_ms: int
    window_end_ms: int
    reasons: list[Any]
    codec: str | None
    width: int | None
    height: int | None
    sample_rate: int | None
    bytes: int
    needs_proxy: bool
    subs_edited: bool
    revision: int
    stt_status: str
    created_at: int
    expires_at: int | None


class ClipPatch(_In):
    status: Literal["opened", "discarded"]


class ProjectOut(BaseModel):
    revision: int
    project: Project


class ProjectIn(_In):
    revision: int
    project: Project


# --- рендер и задачи (этап 3) -------------------------------------------------------

class SnapshotIn(_In):
    t_ms: int = Field(ge=0)
    project: Project


class JobRef(BaseModel):
    job_id: str


class JobOut(BaseModel):
    id: str
    kind: JobKind
    clip_id: str | None
    status: JobStatus
    progress: float
    error: str | None
    result: dict[str, Any] | None = None
    created_at: int
    started_at: int | None
    finished_at: int | None


class ExportOut(BaseModel):
    id: int
    clip_id: str
    path: str
    encoder: str
    created_at: int


# --- библиотека -----------------------------------------------------------------------

class AssetOut(BaseModel):
    sha256: str
    ref: str
    kind: AssetKind
    ext: str
    orig_name: str
    bytes: int
    duration_ms: int | None
    width: int | None
    height: int | None
    font_family: str | None
    normalized: bool
    created_at: int


class AssetImportOut(BaseModel):
    asset: AssetOut
    created: bool
    job_id: str | None


class TemplateOut(BaseModel):
    id: str
    name: str
    origin: Literal["builtin", "local", "pack"]
    body: dict[str, Any]
    is_default: bool = False
    created_at: int
    updated_at: int


class TemplateIn(_In):
    name: str = Field(min_length=1, max_length=80)
    body: dict[str, Any]


class TemplatePatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    body: dict[str, Any] | None = None
    make_default: bool | None = None


# --- кодировщики ----------------------------------------------------------------------

class EncoderResultOut(BaseModel):
    name: str
    ok: bool
    seconds: float
    error: str | None = None


class EncodersOut(BaseModel):
    results: list[EncoderResultOut] = Field(default_factory=list)
    best: str | None = None
    checked_at: int | None = None
    active: str
