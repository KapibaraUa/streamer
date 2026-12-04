"""Логи: маскирование секретов, ротация, структурные события."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from streamer import logging_setup


@pytest.fixture
def log_dir(tmp_path: Path, restore_logging: None) -> Path:
    d = tmp_path / "logs"
    logging_setup.setup(d)
    return d


def read_log(d: Path) -> str:
    for h in logging.getLogger().handlers:
        h.flush()
    return (d / logging_setup.LOG_FILE).read_text(encoding="utf-8")


def test_rotation_settings(log_dir: Path) -> None:
    handlers = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
    assert len(handlers) == 1
    assert handlers[0].maxBytes == 10 * 1024 * 1024
    assert handlers[0].backupCount + 1 == 10


def test_bearer_and_keys_masked(log_dir: Path) -> None:
    log = logging.getLogger("t")
    log.info("Authorization: Bearer abc.DEF-123_xyz")
    log.info("ключ %s", "gsk_ABCDEFGH12345678")
    logging_setup.register_secret("my-very-secret-value")
    log.warning("значение=my-very-secret-value")
    text = read_log(log_dir)
    assert "abc.DEF-123_xyz" not in text
    assert "gsk_ABCDEFGH12345678" not in text
    assert "my-very-secret-value" not in text
    assert text.count("***") == 3


def test_secret_masked_in_traceback(log_dir: Path) -> None:
    logging_setup.register_secret("trace-secret-42")
    try:
        raise ValueError("bad key trace-secret-42")
    except ValueError:
        logging.getLogger("t").exception("ошибка")
    assert "trace-secret-42" not in read_log(log_dir)


def test_log_event(log_dir: Path) -> None:
    logging_setup.log_event("grab_received", channel_id=3, seconds=120)
    text = read_log(log_dir)
    assert 'event=grab_received {"channel_id": 3, "seconds": 120}' in text
