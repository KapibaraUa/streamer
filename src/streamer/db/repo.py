"""Функции доступа к данным. Только параметризованные запросы.

Функции принимают соединение первым аргументом и вызываются через `Database.run`.
Группы для таблиц следующих этапов (сегменты, клипы, ассеты, задачи…) добавляются
вместе с модулями, которые их используют.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from streamer.db import tx

CHANNEL_FIELDS = ("platform", "slug", "url", "display_name", "quality_prefs", "language",
                  "chat_enabled", "kick_chatroom_id", "enabled")


def now_ms() -> int:
    return int(time.time() * 1000)


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


# --- channels ---------------------------------------------------------------

def _channel_out(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["quality_prefs"] = json.loads(d["quality_prefs"])
    d["chat_enabled"] = bool(d["chat_enabled"])
    d["enabled"] = bool(d["enabled"])
    return d


def channels_list(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_channel_out(r) for r in conn.execute("SELECT * FROM channels ORDER BY id")]


def channels_get(conn: sqlite3.Connection, channel_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return _channel_out(r) if r else None


def channels_insert(conn: sqlite3.Connection, *, platform: str, slug: str, url: str,
                    display_name: str, quality_prefs: list[str] | None = None,
                    language: str | None = None) -> int:
    prefs = quality_prefs or ["1080p60", "1080p", "720p60", "best"]
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO channels(platform, slug, url, display_name, quality_prefs, language, "
            "created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (platform, slug, url, display_name, json.dumps(prefs), language, now_ms()))
    return int(cur.lastrowid or 0)


def channels_update(conn: sqlite3.Connection, channel_id: int, **fields: Any) -> None:
    unknown = set(fields) - set(CHANNEL_FIELDS)
    if unknown:
        raise ValueError(f"неизвестные поля: {sorted(unknown)}")
    if not fields:
        return
    values = []
    for k, v in fields.items():
        if k == "quality_prefs":
            v = json.dumps(v)
        elif isinstance(v, bool):
            v = int(v)
        values.append(v)
    assignments = ", ".join(f"{k} = ?" for k in fields)  # имена полей — из белого списка
    with tx(conn):
        conn.execute(f"UPDATE channels SET {assignments} WHERE id = ?", (*values, channel_id))


def channels_delete(conn: sqlite3.Connection, channel_id: int) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    return cur.rowcount > 0
