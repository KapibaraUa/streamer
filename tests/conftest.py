"""Общие фикстуры тестов."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from streamer import paths
from streamer.db import Database


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Тесты `@pytest.mark.ffmpeg` пропускаются, если `ffmpeg` не найден."""
    if paths.bin_path("ffmpeg").exists():
        return
    skip = pytest.mark.skip(reason="ffmpeg не найден (uv run python packaging/fetch_binaries.py)")
    for item in items:
        if "ffmpeg" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Временная папка данных приложения."""
    d = tmp_path / "data"
    monkeypatch.setenv("STREAMER_DATA_DIR", str(d))
    paths.ensure_dirs()
    return d


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    """База во временном файле с применёнными миграциями."""
    database = Database(tmp_path / "streamer.db")
    database.open_sync()
    yield database
    database.close()


@pytest.fixture
def ffmpeg() -> Path:
    p = paths.bin_path("ffmpeg")
    if not p.exists():
        pytest.skip("ffmpeg не найден")
    return p


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    for h in handlers:
        root.addHandler(h)
    root.setLevel(level)
