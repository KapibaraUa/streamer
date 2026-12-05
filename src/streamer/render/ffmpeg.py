"""Запуск `ffmpeg`/`ffprobe` (через Job Object) и разбор ответа `ffprobe`.

Этап 2: только то, что нужно извлечению клипа. Прогресс и отмена рендера — этап 3.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from streamer import paths, winproc

log = logging.getLogger(__name__)


class FfmpegError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProbeInfo:
    codec: str | None
    width: int | None
    height: int | None
    fps: float | None
    audio_codec: str | None
    sample_rate: int | None
    duration_ms: int | None

    @property
    def video_key(self) -> tuple[str | None, int | None, int | None]:
        return (self.codec, self.width, self.height)


def ffmpeg_bin() -> str:
    return str(paths.bin_path("ffmpeg"))


def ffprobe_bin() -> str:
    return str(paths.bin_path("ffprobe"))


async def run(argv: list[str], *, timeout: float = 300.0, cwd: Path | None = None) -> bytes:
    """Запустить процесс и вернуть stdout; ненулевой код → `FfmpegError` с хвостом stderr."""
    proc = await winproc.spawn(argv, stdout=asyncio.subprocess.PIPE,
                               stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL,
                               cwd=str(cwd) if cwd else None)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        tail = err.decode("utf-8", "replace")[-1500:]
        raise FfmpegError(f"{Path(argv[0]).name} завершился с кодом {proc.returncode}: {tail}")
    return out


def _fps(rate: str | None) -> float | None:
    if not rate or rate == "0/0":
        return None
    num, _, den = rate.partition("/")
    try:
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return None


def parse_probe(data: dict[str, Any]) -> ProbeInfo:
    streams = data.get("streams") or []
    v: dict[str, Any] = next((s for s in streams if s.get("codec_type") == "video"), {})
    a: dict[str, Any] = next((s for s in streams if s.get("codec_type") == "audio"), {})
    dur = (data.get("format") or {}).get("duration")
    return ProbeInfo(
        codec=v.get("codec_name"), width=v.get("width"), height=v.get("height"),
        fps=_fps(v.get("avg_frame_rate")) or _fps(v.get("r_frame_rate")),
        audio_codec=a.get("codec_name"),
        sample_rate=int(a["sample_rate"]) if a.get("sample_rate") else None,
        duration_ms=round(float(dur) * 1000) if dur not in (None, "N/A") else None,
    )


async def probe(path: Path) -> ProbeInfo:
    out = await run([ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_streams",
                     "-show_format", str(path)], timeout=60)
    return parse_probe(json.loads(out or b"{}"))
