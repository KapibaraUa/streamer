"""Доступ к SQLite.

Соединение открывается и используется в одном потоке-исполнителе
(`Database.run`); миграции выполняются там же. Вычисления (VAD, `sha256`,
волна) идут в отдельном исполнителе `compute_executor` с 2 потоками.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATION_RE = re.compile(r"^(\d{4})_[\w-]+\.sql$")

T = TypeVar("T")

compute_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="compute")


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


@contextlib.contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Явная транзакция (соединение работает в режиме autocommit)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[tuple[int, Path]]:
    found = []
    for p in directory.iterdir():
        m = _MIGRATION_RE.match(p.name)
        if m:
            found.append((int(m.group(1)), p))
    found.sort()
    numbers = [n for n, _ in found]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError(f"номера миграций должны идти подряд с 1: {numbers}")
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection, db_file: Path | None,
            directory: Path = MIGRATIONS_DIR) -> list[int]:
    """Применяет новые миграции; перед этим копирует базу в `<db>.bak-<версия>`.

    Копия не делается, если схемы ещё нет (версия 0). Возвращает номера применённых миграций.
    """
    current = schema_version(conn)
    pending = [(n, p) for n, p in migration_files(directory) if n > current]
    if not pending:
        return []
    if current > 0 and db_file is not None:
        backup = db_file.with_name(f"{db_file.name}.bak-{current}")
        dst = sqlite3.connect(str(backup))
        try:
            conn.backup(dst)
        finally:
            dst.close()
        log.info("копия базы перед миграцией: %s", backup)
    applied = []
    for number, path in pending:
        sql = path.read_text(encoding="utf-8")
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        applied.append(number)
        log.info("миграция %04d применена", number)
    return applied


class Database:
    """Одно соединение SQLite в одном потоке."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db")
        self._conn: sqlite3.Connection | None = None

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect(self.path)
        migrate(self._conn, self.path)

    def open_sync(self) -> None:
        """Открывает базу и применяет миграции (до запуска цикла asyncio)."""
        self._executor.submit(self._open).result()

    def call_sync(self, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
        """Выполнить `fn(conn, ...)` в потоке базы и дождаться результата (вне цикла)."""
        fut: Future[T] = self._executor.submit(self._call, fn, *args, **kw)
        return fut.result()

    async def run(self, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
        """Выполнить `fn(conn, ...)` в потоке базы из цикла asyncio."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, partial(self._call, fn, *args, **kw))

    def _call(self, fn: Callable[..., T], *args: Any, **kw: Any) -> T:
        if self._conn is None:
            raise RuntimeError("база не открыта")
        return fn(self._conn, *args, **kw)

    def close(self) -> None:
        def _close() -> None:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

        self._executor.submit(_close).result()
        self._executor.shutdown(wait=True)
