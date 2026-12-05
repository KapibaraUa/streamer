"""Запуск `ffmpeg`/`ffprobe` (через Job Object) и разбор ответа `ffprobe`.

`run` — короткие вызовы (склейка, `ffprobe`); `run_progress` — рендер с прогрессом и отменой.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import deque
from collections.abc import Callable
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


ProgressFn = Callable[[float], None]


async def run_progress(argv: list[str], *, total_s: float, on_progress: ProgressFn | None = None,
                       cancel: asyncio.Event | None = None, cwd: Path | None = None) -> None:
    """Запуск с `-progress pipe:1`: доля готовности 0..1 в `on_progress`.

    Отмена (`cancel.set()`) завершает процесс и поднимает `asyncio.CancelledError`.
    Ошибка — `FfmpegError` с последними 50 строками stderr.
    """
    proc = await winproc.spawn(argv, stdout=asyncio.subprocess.PIPE,
                               stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL,
                               cwd=str(cwd) if cwd else None)
    assert proc.stdout is not None and proc.stderr is not None
    err_lines: deque[str] = deque(maxlen=50)

    async def read_progress() -> None:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            key, _, value = raw.decode("utf-8", "replace").strip().partition("=")
            if key == "out_time_us" and value.isdigit() and on_progress and total_s > 0:
                on_progress(min(1.0, int(value) / 1e6 / total_s))

    async def read_err() -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            err_lines.append(raw.decode("utf-8", "replace").rstrip())

    readers = asyncio.gather(read_progress(), read_err())
    waiter = asyncio.ensure_future(proc.wait())
    stopper = asyncio.ensure_future(cancel.wait()) if cancel else None
    try:
        done, _ = await asyncio.wait({waiter, *([stopper] if stopper else [])},
                                     return_when=asyncio.FIRST_COMPLETED)
        if waiter not in done:
            raise asyncio.CancelledError()
        await readers
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        readers.cancel()
        with contextlib.suppress(BaseException):
            await readers
        raise
    finally:
        if stopper:
            stopper.cancel()
    if proc.returncode != 0:
        raise FfmpegError(f"ffmpeg завершился с кодом {proc.returncode}: "
                          + "\n".join(err_lines))
    if on_progress:
        on_progress(1.0)
