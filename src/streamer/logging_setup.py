"""Логи: ротация, маскирование секретов, структурные события для приёмки."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

LOG_FILE = "streamer.log"
MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 9  # 10 файлов вместе с текущим

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/=]+", re.IGNORECASE)
_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9]{8,}")  # формат ключей Groq
_MASK = "***"

_secrets: set[str] = set()
_secrets_lock = threading.Lock()

events_log = logging.getLogger("streamer.events")


def register_secret(value: str) -> None:
    """Значение будет заменяться на `***` во всех записях лога."""
    if value and len(value) >= 4:
        with _secrets_lock:
            _secrets.add(value)


def mask(text: str) -> str:
    text = _BEARER_RE.sub(lambda m: m.group(1) + _MASK, text)
    text = _KEY_RE.sub(_MASK, text)
    with _secrets_lock:
        for s in _secrets:
            text = text.replace(s, _MASK)
    return text


class SecretFilter(logging.Filter):
    """Маскирует секреты в готовом тексте записи (включая аргументы и трассировку)."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        masked = mask(message)
        if record.exc_text:
            record.exc_text = mask(record.exc_text)
        record.msg, record.args = masked, None
        return True


def setup(logs_dir: Path, *, console: bool = False, level: int = logging.INFO) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(logs_dir / LOG_FILE, maxBytes=MAX_BYTES,
                            backupCount=BACKUP_COUNT, encoding="utf-8")
    ]
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(SecretFilter())
        root.addHandler(h)


def log_event(name: str, **fields: Any) -> None:
    """Структурное событие: `event=<name> {json}`.

    Используемые имена: `grab_received`, `source_ready`, `candidate_created`
    (с `first_signal_stream_ms` и `pc_clock_offset_ms`).
    """
    events_log.info("event=%s %s", name, json.dumps(fields, ensure_ascii=False, default=str))
