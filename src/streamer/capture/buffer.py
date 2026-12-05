"""Кольцевой буфер: файлы сегментов в `buffer/<channel_id>/` и строки индекса в `segments`.

Очистка и извлечение клипа берут один и тот же замок канала: пока клип делает жёсткие
ссылки на сегменты, очистка этого канала ждёт.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from streamer.capture.hls_reader import SegmentMeta
from streamer.db import Database, repo

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WrittenSegment:
    id: int
    path: Path
    stream_ms: int
    duration_ms: int


def _write_file(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _unlink(path: Path) -> bool:
    """`False`, если файл занят (Windows) — строка индекса остаётся до следующей очистки."""
    try:
        path.unlink(missing_ok=True)
        return True
    except PermissionError:
        return False


class Buffer:
    def __init__(self, db: Database, root: Path) -> None:
        self.db = db
        self.root = root
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._init_paths: dict[int, Path] = {}   # session_id → текущий init-сегмент
        self._init_counter: dict[int, int] = defaultdict(int)
        self._approx_marked: set[int] = set()

    def lock(self, channel_id: int) -> asyncio.Lock:
        return self._locks[channel_id]

    def channel_dir(self, channel_id: int) -> Path:
        return self.root / str(channel_id)

    # --- сессии ---

    async def open_session(self, channel_id: int) -> int:
        self.channel_dir(channel_id).mkdir(parents=True, exist_ok=True)
        return await self.db.run(repo.sessions_open, channel_id)

    async def close_session(self, session_id: int) -> None:
        self._init_paths.pop(session_id, None)
        self._init_counter.pop(session_id, None)
        self._approx_marked.discard(session_id)
        await self.db.run(repo.sessions_close, session_id)

    # --- запись ---

    async def write_segment(self, channel_id: int, session_id: int, data: bytes,
                            meta: SegmentMeta) -> WrittenSegment:
        d = self.channel_dir(channel_id)
        if meta.init_data is not None:
            n = self._init_counter[session_id]
            self._init_counter[session_id] = n + 1
            init_path = d / f"{session_id}_init{n}.mp4"
            await asyncio.to_thread(_write_file, init_path, meta.init_data)
            self._init_paths[session_id] = init_path
        init = self._init_paths.get(session_id) if meta.ext == "m4s" else None
        if meta.ext == "m4s" and init is None:
            raise ValueError("сегмент fMP4 без init-сегмента")
        path = d / f"{session_id}_{meta.media_seq}.{meta.ext}"
        await asyncio.to_thread(_write_file, path, data)
        if meta.time_approx and session_id not in self._approx_marked:
            self._approx_marked.add(session_id)
            await self.db.run(repo.sessions_set_time_approx, session_id)
        seg_id = await self.db.run(
            repo.segments_insert, channel_id=channel_id, session_id=session_id,
            media_seq=meta.media_seq, stream_ms=meta.stream_ms, duration_ms=meta.duration_ms,
            path=str(path), bytes_=len(data), init_path=str(init) if init else None,
            discontinuity=meta.discontinuity, gap_before=meta.gap_before)
        return WrittenSegment(seg_id, path, meta.stream_ms, meta.duration_ms)

    # --- очистка ---

    async def trim(self, channel_id: int, now_stream_ms: int, window_ms: int) -> int:
        """Удалить сегменты, закончившиеся раньше `now_stream_ms − window_ms`."""
        async with self.lock(channel_id):
            rows = await self.db.run(repo.segments_older_than, channel_id,
                                     now_stream_ms - window_ms)
            return await self._delete_rows(rows)

    async def drop_session(self, session_id: int, channel_id: int) -> int:
        """Удалить закрытую сессию целиком (файлы, строки сегментов и саму сессию)."""
        async with self.lock(channel_id):
            rows = await self.db.run(repo.segments_of_session, session_id)
            deleted = await self._delete_rows(rows)
            if deleted == len(rows):
                await self.db.run(repo.sessions_delete, session_id)
            return deleted

    async def _delete_rows(self, rows: list[dict[str, object]]) -> int:
        removed: list[int] = []
        inits: set[str] = set()
        for r in rows:
            if await asyncio.to_thread(_unlink, Path(str(r["path"]))):
                removed.append(int(str(r["id"])))
                if r["init_path"]:
                    inits.add(str(r["init_path"]))
        await self.db.run(repo.segments_delete, removed)
        for init in inits:
            if not await self.db.run(repo.segments_init_in_use, init):
                await asyncio.to_thread(_unlink, Path(init))
        if len(removed) < len(rows):
            log.info("занято файлов буфера: %d, удалим при следующей очистке",
                     len(rows) - len(removed))
        return len(removed)

    # --- справки ---

    async def latest_stream_ms(self, channel_id: int) -> int | None:
        """Конец последнего записанного сегмента (время потока)."""
        row = await self.db.run(repo.segments_latest, channel_id)
        if row is None:
            return None
        return int(row["stream_ms"]) + int(row["duration_ms"])

    async def used_bytes(self) -> int:
        return await self.db.run(repo.segments_total_bytes)
