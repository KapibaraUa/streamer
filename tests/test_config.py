"""Настройки: значения по умолчанию, проверка диапазонов, служебные ключи."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from streamer import config
from streamer.db import Database


def test_defaults(db: Database) -> None:
    s = db.call_sync(config.load)
    assert s.port == 8765
    assert s.buffer_window_min == 15
    assert s.disk_limit_gb == 50
    assert s.grab_seconds == 120
    assert s.chat_k == 3
    assert s.kick_chat_enabled is True
    assert s.stt_model == "whisper-large-v3-turbo"


def test_save_and_reload(db: Database) -> None:
    db.call_sync(config.save, {"grab_seconds": 60, "reaction_words": ["W"]})
    s = db.call_sync(config.load)
    assert s.grab_seconds == 60
    assert s.reaction_words == ["W"]


def test_out_of_range_not_saved(db: Database) -> None:
    with pytest.raises(ValidationError):
        db.call_sync(config.save, {"grab_seconds": 60, "chat_k": 0.1})
    assert db.call_sync(config.load).grab_seconds == 120


def test_internal_keys_ignored_by_load(db: Database) -> None:
    db.call_sync(config.set_internal, "_sessions", {"x": 1})
    assert db.call_sync(config.get_internal, "_sessions") == {"x": 1}
    assert "_sessions" not in db.call_sync(config.load).model_dump()
    with pytest.raises(ValueError):
        db.call_sync(config.set_internal, "sessions", {})
