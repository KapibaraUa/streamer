"""Пути приложения (слой совместимости ОС).

Все пути данных — внутри `%LOCALAPPDATA%\\Streamer`. Переменная окружения
`STREAMER_DATA_DIR` переопределяет папку данных (тесты, отладка).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "Streamer"
_PACKAGE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _PACKAGE_DIR.parents[1]


def is_frozen() -> bool:
    """Запущено ли приложение из сборки PyInstaller."""
    return bool(getattr(sys, "frozen", False))


def data_dir() -> Path:
    override = os.environ.get("STREAMER_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def db_path() -> Path:
    return data_dir() / "streamer.db"


def instance_file() -> Path:
    return data_dir() / "instance.json"


def buffer_dir() -> Path:
    return data_dir() / "buffer"


def clips_dir() -> Path:
    return data_dir() / "clips"


def assets_dir() -> Path:
    return data_dir() / "assets"


def logs_dir() -> Path:
    return data_dir() / "logs"


def default_exports_dir() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()) / "Videos" / APP_NAME


def exports_dir(configured: str | None) -> Path:
    """Папка экспорта: из настроек или по умолчанию `%USERPROFILE%\\Videos\\Streamer`."""
    return Path(configured) if configured else default_exports_dir()


def ensure_dirs() -> None:
    for d in (data_dir(), buffer_dir(), clips_dir(), assets_dir(), logs_dir()):
        d.mkdir(parents=True, exist_ok=True)


def bin_path(name: str) -> Path:
    """Путь к встроенному `ffmpeg.exe`/`ffprobe.exe`.

    В сборке — рядом с exe; в разработке — `packaging/bin/`, а если там нет —
    программа из `PATH` (удобно до запуска `fetch_binaries.py`).
    """
    exe = name if name.endswith(".exe") else f"{name}.exe"
    if is_frozen():
        return Path(sys.executable).parent / exe
    local = _REPO_ROOT / "packaging" / "bin" / exe
    if local.exists():
        return local
    found = shutil.which(name)
    return Path(found) if found else local


def resource_path(rel: str) -> Path:
    """Ресурсы пакета: модель VAD, шрифт и шаблон по умолчанию."""
    return _PACKAGE_DIR / "resources" / rel


def web_dist_dir() -> Path:
    """Собранный интерфейс (`web/dist` в разработке, `web_dist` в сборке)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "web_dist"
    return _REPO_ROOT / "web" / "dist"


def same_volume(a: Path, b: Path) -> bool:
    """Лежат ли пути на одном томе (условие для жёстких ссылок)."""
    def existing(p: Path) -> Path:
        p = p.resolve()
        while not p.exists() and p != p.parent:
            p = p.parent
        return p

    try:
        return os.stat(existing(a)).st_dev == os.stat(existing(b)).st_dev
    except OSError:
        return False
