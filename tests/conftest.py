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


def _make_hls(ffmpeg: Path, out: Path, *, size: str, seconds: int, fmp4: bool) -> Path:
    """Короткий поток HLS из `ffmpeg -f lavfi`: сегменты по 1 с, ключевой кадр каждую секунду."""
    import subprocess

    out.mkdir(parents=True, exist_ok=True)
    ext = "m4s" if fmp4 else "ts"
    argv = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
            "-keyint_min", "30", "-sc_threshold", "0", "-c:a", "aac", "-b:a", "64k",
            "-f", "hls", "-hls_time", "1", "-hls_list_size", "0",
            "-hls_segment_filename", str(out / f"seg_%d.{ext}")]
    if fmp4:
        argv += ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4"]
    argv.append(str(out / "index.m3u8"))
    subprocess.run(argv, check=True, cwd=out)  # init.mp4 пишется в текущую папку
    return out / "index.m3u8"


@pytest.fixture(scope="session")
def hls_media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Плейлисты HLS для тестов извлечения: TS 320x180, TS 640x360, fMP4 320x180."""
    ff = paths.bin_path("ffmpeg")
    if not ff.exists():
        pytest.skip("ffmpeg не найден")
    root = tmp_path_factory.mktemp("hls")
    return {
        "ts": _make_hls(ff, root / "ts", size="320x180", seconds=12, fmp4=False),
        "ts_big": _make_hls(ff, root / "ts_big", size="640x360", seconds=6, fmp4=False),
        "fmp4": _make_hls(ff, root / "fmp4", size="320x180", seconds=8, fmp4=True),
    }
