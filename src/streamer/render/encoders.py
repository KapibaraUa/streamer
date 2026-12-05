"""Проверка кодировщиков H.264: NVENC → AMF → QSV → libx264.

Проба кодирует 2 с `color` 1080x1920@60 теми же флагами, что экспорт
(`compiler.encoder_args`). Первый успешный становится кодировщиком по умолчанию,
если пользователь не выбрал другой. Результаты — в служебной настройке `_encoders`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from streamer import config
from streamer.db import Database
from streamer.edl.compiler import ENCODERS, encoder_args
from streamer.render import ffmpeg

log = logging.getLogger(__name__)

PROBE_KEY = "_encoders"
PROBE_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class EncoderResult:
    name: str
    ok: bool
    seconds: float
    error: str | None = None


_NOISE = ("Nothing was written", "Conversion failed", "Error while opening encoder",
          "Could not open encoder", "Error sending frames", "Task finished with error",
          "Terminating thread")


def probe_error(text: str) -> str:
    """Самая содержательная строка ошибки `ffmpeg` (без общих итоговых сообщений)."""
    text = re.sub(r"^\S+ завершился с кодом -?\d+: ", "", text.strip())
    lines = [re.sub(r"^\[[^\]]+ @ [0-9a-fx]+\] ", "", ln.strip())
             for ln in text.splitlines() if ln.strip()]
    useful = [ln for ln in lines if not any(n in ln for n in _NOISE)]
    return ((useful or lines or ["ошибка"])[0])[:300]


async def probe_one(name: str) -> EncoderResult:
    argv = [ffmpeg.ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=size=1080x1920:rate=60", "-t", "2",
            *encoder_args(name, preview=False, fps=60), "-f", "null", "-"]
    t0 = time.monotonic()
    try:
        await ffmpeg.run(argv, timeout=PROBE_TIMEOUT_S)
    except (ffmpeg.FfmpegError, TimeoutError, OSError) as e:
        return EncoderResult(name, False, round(time.monotonic() - t0, 2), probe_error(str(e)))
    return EncoderResult(name, True, round(time.monotonic() - t0, 2))


async def probe(db: Database) -> dict[str, Any]:
    """Проверить все кодировщики по порядку и сохранить результат."""
    results = []
    for name in ENCODERS:
        r = await probe_one(name)
        log.info("кодировщик %s: %s за %.2f с%s", name, "работает" if r.ok else "не работает",
                 r.seconds, f" ({r.error})" if r.error else "")
        results.append(r)
    best = next((r.name for r in results if r.ok), None)
    state = {"results": [asdict(r) for r in results], "best": best,
             "checked_at": int(time.time() * 1000)}
    await db.run(config.set_internal, PROBE_KEY, state)
    return state


async def stored(db: Database) -> dict[str, Any] | None:
    value = await db.run(config.get_internal, PROBE_KEY)
    return value if isinstance(value, dict) else None


def choose(settings_encoder: str | None, state: dict[str, Any] | None) -> str:
    """Кодировщик для рендера: выбранный пользователем, иначе лучший из проверки."""
    ok = {r["name"] for r in (state or {}).get("results", []) if r.get("ok")}
    if settings_encoder in ENCODERS and (not ok or settings_encoder in ok):
        return settings_encoder
    best = (state or {}).get("best")
    return best if isinstance(best, str) and best in ENCODERS else "libx264"


async def probe_in_background(db: Database) -> asyncio.Task[dict[str, Any]] | None:
    """При первом запуске: проверка в фоне, если её ещё не было."""
    if await stored(db) is not None:
        return None
    return asyncio.create_task(probe(db), name="encoder-probe")
