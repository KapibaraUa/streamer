"""Лимит диска. Этап 2: только проверка перед извлечением (`check`).

Периодическое удаление кандидатов с истёкшим сроком и отклонённых клипов — этап 6.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from streamer.config import Settings
from streamer.db import Database, repo

GB = 1024**3
MANUAL_RESERVE_BYTES = 2 * GB   # ручной захват работает ещё 2 ГБ сверх лимита
MIN_FREE_BYTES = 2 * GB         # и пока на томе свободно не меньше 2 ГБ


@dataclass(frozen=True)
class DiskState:
    used_bytes: int
    limit_bytes: int
    free_bytes: int

    def allows(self, kind: str) -> bool:
        if kind == "auto":
            return self.used_bytes < self.limit_bytes
        return (self.used_bytes < self.limit_bytes + MANUAL_RESERVE_BYTES
                and self.free_bytes >= MIN_FREE_BYTES)


async def disk_state(db: Database, settings: Settings, data_dir: Path) -> DiskState:
    used = (await db.run(repo.segments_total_bytes) + await db.run(repo.clips_total_bytes)
            + await db.run(repo.assets_total_bytes))
    free = shutil.disk_usage(data_dir).free
    return DiskState(used, int(settings.disk_limit_gb * GB), free)


async def check(db: Database, settings: Settings, data_dir: Path, kind: str) -> bool:
    return (await disk_state(db, settings, data_dir)).allows(kind)
