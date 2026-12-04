"""Настройки приложения: значения по умолчанию и допустимые диапазоны.

Это единственный источник значений по умолчанию. Хранение — таблица `settings`
базы: одна строка на поле, значение в JSON. Служебные ключи начинаются с `_`
(например, `_sessions`) и в модель не попадают.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from streamer.db import tx

DEFAULT_REACTION_WORDS = ["KEKW", "LUL", "OMEGALUL", "???"]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # Сервер
    port: int = Field(8765, ge=1024, le=65535)

    # Буфер, диск, кандидаты
    buffer_window_min: int = Field(15, ge=2, le=120)
    disk_limit_gb: float = Field(50.0, ge=2.0, le=10_000.0)
    candidate_ttl_h: int = Field(48, ge=1, le=24 * 30)
    grab_seconds: int = Field(120, ge=10, le=900)
    live_poll_s: int = Field(60, ge=15, le=900)

    # Детектор: чат
    chat_bucket_s: int = Field(5, ge=1, le=60)
    chat_baseline_min: int = Field(10, ge=1, le=120)
    chat_k: float = Field(3.0, ge=1.0, le=20.0)
    chat_min_messages: int = Field(10, ge=1, le=1000)
    reaction_words: list[str] = Field(default_factory=lambda: list(DEFAULT_REACTION_WORDS),
                                      max_length=100)
    reaction_weight: float = Field(2.0, ge=1.0, le=10.0)
    chat_window_before_s: int = Field(60, ge=0, le=300)
    chat_window_after_s: int = Field(15, ge=0, le=120)

    # Детектор: аудио
    audio_window_before_s: int = Field(45, ge=0, le=300)
    audio_window_after_s: int = Field(15, ge=0, le=120)
    loud_db: float = Field(9.0, ge=1.0, le=40.0)
    loud_min_s: float = Field(1.0, ge=0.1, le=10.0)
    vad_threshold: float = Field(0.5, ge=0.05, le=0.95)
    vad_share: float = Field(0.5, ge=0.05, le=1.0)

    # Детектор: слияние
    merge_gap_s: int = Field(30, ge=0, le=300)
    cooldown_s: int = Field(60, ge=0, le=600)
    candidate_max_s: int = Field(180, ge=30, le=600)

    # Kick. Чат Kick идёт через Centrifugo (spikes/RESULTS.md, прототип 1).
    kick_chat_enabled: bool = True
    kick_realtime_api: str = "https://web.kick.com/api/v1/realtime"

    # STT
    stt_base_url: str = "https://api.groq.com/openai/v1"
    stt_model: str = "whisper-large-v3-turbo"
    stt_daily_audio_min: int = Field(60, ge=0, le=24 * 60)
    stt_daily_requests: int = Field(200, ge=0, le=100_000)

    # Папки и рендер
    exports_dir: str | None = None
    encoder: str | None = None


def load(conn: sqlite3.Connection) -> Settings:
    """Читает настройки из базы; неизвестные и служебные ключи пропускаются."""
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data: dict[str, Any] = {}
    for key, value in rows:
        if key in Settings.model_fields:
            data[key] = json.loads(value)
    return Settings.model_validate(data)


def save(conn: sqlite3.Connection, patch: dict[str, Any]) -> Settings:
    """Проверяет изменения моделью `Settings` и сохраняет их.

    Ошибка проверки (`pydantic.ValidationError`) ничего не сохраняет.
    """
    current = load(conn)
    merged = Settings.model_validate({**current.model_dump(), **patch})
    dumped = merged.model_dump()
    with tx(conn):
        conn.executemany(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, json.dumps(dumped[k], ensure_ascii=False)) for k in patch],
        )
    return merged


def get_internal(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    """Служебное значение (`_sessions` и т. п.)."""
    if not key.startswith("_"):
        raise ValueError("служебный ключ должен начинаться с '_'")
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_internal(conn: sqlite3.Connection, key: str, value: Any) -> None:
    if not key.startswith("_"):
        raise ValueError("служебный ключ должен начинаться с '_'")
    with tx(conn):
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
