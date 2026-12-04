"""Миграции базы: применение по порядку, копия перед миграцией, откат при ошибке."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from streamer.db import MIGRATIONS_DIR, connect, migrate, migration_files, schema_version

EXPECTED_TABLES = {"settings", "channels", "capture_sessions", "segments", "clips", "signals",
                   "assets", "templates", "jobs", "api_usage", "exports"}


def tables(conn) -> set[str]:  # type: ignore[no-untyped-def]
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r[0] for r in rows} - {"sqlite_sequence"}


def test_fresh_database(tmp_path: Path) -> None:
    db_file = tmp_path / "s.db"
    conn = connect(db_file)
    assert migrate(conn, db_file) == [1]
    assert schema_version(conn) == 1
    assert tables(conn) == EXPECTED_TABLES
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert not list(tmp_path.glob("*.bak-*")), "для новой базы копия не нужна"
    assert migrate(conn, db_file) == []


def test_backup_before_new_migration(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    mig.mkdir()
    shutil.copy(MIGRATIONS_DIR / "0001_init.sql", mig)
    db_file = tmp_path / "s.db"
    conn = connect(db_file)
    migrate(conn, db_file, mig)
    conn.execute("INSERT INTO settings(key, value) VALUES('k', '1')")

    (mig / "0002_extra.sql").write_text("CREATE TABLE extra (a INTEGER);", encoding="utf-8")
    assert migrate(conn, db_file, mig) == [2]
    assert schema_version(conn) == 2
    backup = tmp_path / "s.db.bak-1"
    assert backup.exists()
    bconn = connect(backup)
    assert schema_version(bconn) == 1
    assert bconn.execute("SELECT value FROM settings WHERE key = 'k'").fetchone()[0] == "1"
    assert "extra" not in tables(bconn)


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    mig = tmp_path / "migrations"
    mig.mkdir()
    shutil.copy(MIGRATIONS_DIR / "0001_init.sql", mig)
    (mig / "0002_bad.sql").write_text("CREATE TABLE half (a INTEGER);\nTHIS IS NOT SQL;",
                                      encoding="utf-8")
    db_file = tmp_path / "s.db"
    conn = connect(db_file)
    with pytest.raises(Exception, match="syntax"):
        migrate(conn, db_file, mig)
    assert schema_version(conn) == 1
    assert "half" not in tables(conn)


def test_migration_numbers_must_be_contiguous(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("", encoding="utf-8")
    (tmp_path / "0003_c.sql").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError):
        migration_files(tmp_path)


def test_foreign_keys_cascade(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    migrate(conn, None)
    conn.execute("INSERT INTO channels(platform, slug, url, display_name, created_at) "
                 "VALUES('twitch', 'a', 'u', 'A', 0)")
    conn.execute("INSERT INTO capture_sessions(channel_id, started_at) VALUES(1, 0)")
    conn.execute("INSERT INTO clips(id, channel_id, channel_name, kind, status, window_start_ms, "
                 "window_end_ms, created_at) VALUES('c1', 1, 'A', 'manual', 'opened', 0, 1, 0)")
    conn.execute("DELETE FROM channels WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM capture_sessions").fetchone()[0] == 0
    assert conn.execute("SELECT channel_id FROM clips").fetchone()[0] is None
