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


# --- capture_sessions -------------------------------------------------------------

def sessions_open(conn: sqlite3.Connection, channel_id: int, time_approx: bool = False) -> int:
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO capture_sessions(channel_id, started_at, time_approx) VALUES(?, ?, ?)",
            (channel_id, now_ms(), int(time_approx)))
    return int(cur.lastrowid or 0)


def sessions_close(conn: sqlite3.Connection, session_id: int) -> None:
    with tx(conn):
        conn.execute("UPDATE capture_sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                     (now_ms(), session_id))


def sessions_set_time_approx(conn: sqlite3.Connection, session_id: int) -> None:
    with tx(conn):
        conn.execute("UPDATE capture_sessions SET time_approx = 1 WHERE id = ?", (session_id,))


def sessions_close_dangling(conn: sqlite3.Connection) -> int:
    """При запуске: сессии, не закрытые прошлым запуском, закрываются."""
    with tx(conn):
        cur = conn.execute("UPDATE capture_sessions SET ended_at = ? WHERE ended_at IS NULL",
                           (now_ms(),))
    return cur.rowcount


def sessions_ended_before(conn: sqlite3.Connection, before_ms: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT id FROM capture_sessions WHERE ended_at IS NOT NULL AND ended_at < ?",
        (before_ms,))]


def sessions_channel(conn: sqlite3.Connection, session_id: int) -> int | None:
    r = conn.execute("SELECT channel_id FROM capture_sessions WHERE id = ?",
                     (session_id,)).fetchone()
    return int(r[0]) if r else None


def sessions_delete(conn: sqlite3.Connection, session_id: int) -> None:
    with tx(conn):
        conn.execute("DELETE FROM capture_sessions WHERE id = ?", (session_id,))


def sessions_time_approx(conn: sqlite3.Connection, session_ids: list[int]) -> bool:
    if not session_ids:
        return False
    marks = ",".join("?" * len(session_ids))
    r = conn.execute(f"SELECT MAX(time_approx) FROM capture_sessions WHERE id IN ({marks})",
                     session_ids).fetchone()
    return bool(r[0])


# --- segments ---------------------------------------------------------------------

def segments_insert(conn: sqlite3.Connection, *, channel_id: int, session_id: int,
                    media_seq: int, stream_ms: int, duration_ms: int, path: str, bytes_: int,
                    init_path: str | None, discontinuity: bool, gap_before: str | None) -> int:
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO segments(channel_id, session_id, media_seq, stream_ms, duration_ms, "
            "path, bytes, init_path, discontinuity, gap_before) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (channel_id, session_id, media_seq, stream_ms, duration_ms, path, bytes_, init_path,
             int(discontinuity), gap_before))
    return int(cur.lastrowid or 0)


def segments_in_window(conn: sqlite3.Connection, channel_id: int, start_ms: int,
                       end_ms: int) -> list[dict[str, Any]]:
    """Сегменты, перекрывающие `[start_ms, end_ms)`, в порядке записи."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM segments WHERE channel_id = ? AND stream_ms < ? "
        "AND stream_ms + duration_ms > ? ORDER BY session_id, media_seq",
        (channel_id, end_ms, start_ms))]


def segments_older_than(conn: sqlite3.Connection, channel_id: int,
                        stream_ms: int) -> list[dict[str, Any]]:
    """Сегменты, целиком закончившиеся раньше `stream_ms`."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM segments WHERE channel_id = ? AND stream_ms + duration_ms < ?",
        (channel_id, stream_ms))]


def segments_of_session(conn: sqlite3.Connection, session_id: int) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM segments WHERE session_id = ? ORDER BY media_seq", (session_id,))]


def segments_delete(conn: sqlite3.Connection, ids: list[int]) -> None:
    if not ids:
        return
    with tx(conn):
        conn.executemany("DELETE FROM segments WHERE id = ?", [(i,) for i in ids])


def segments_init_in_use(conn: sqlite3.Connection, init_path: str) -> bool:
    return conn.execute("SELECT 1 FROM segments WHERE init_path = ? LIMIT 1",
                        (init_path,)).fetchone() is not None


def segments_latest(conn: sqlite3.Connection, channel_id: int) -> dict[str, Any] | None:
    """Последний записанный сегмент канала (по порядку записи)."""
    return _row(conn.execute(
        "SELECT * FROM segments WHERE channel_id = ? ORDER BY session_id DESC, media_seq DESC "
        "LIMIT 1", (channel_id,)).fetchone())


def segments_span(conn: sqlite3.Connection, channel_id: int) -> tuple[int, int] | None:
    """Начало первого и конец последнего сегмента канала в буфере (время потока)."""
    r = conn.execute("SELECT MIN(stream_ms), MAX(stream_ms + duration_ms) FROM segments "
                     "WHERE channel_id = ?", (channel_id,)).fetchone()
    return (int(r[0]), int(r[1])) if r and r[0] is not None else None


def segments_channels(conn: sqlite3.Connection) -> list[int]:
    return [r[0] for r in conn.execute("SELECT DISTINCT channel_id FROM segments")]


def segments_total_bytes(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(SUM(bytes), 0) FROM segments").fetchone()[0])


# --- clips ------------------------------------------------------------------------

CLIP_UPDATABLE = ("status", "codec", "width", "height", "sample_rate", "bytes", "needs_proxy",
                  "subs_edited", "revision", "stt_status", "expires_at")


def _clip_out(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["reasons"] = json.loads(d["reasons"])
    d["needs_proxy"] = bool(d["needs_proxy"])
    d["subs_edited"] = bool(d["subs_edited"])
    return d


def clips_insert(conn: sqlite3.Connection, *, clip_id: str, channel_id: int | None,
                 channel_name: str, kind: str, status: str, window_start_ms: int,
                 window_end_ms: int, reasons: list[Any], codec: str | None, width: int | None,
                 height: int | None, sample_rate: int | None, bytes_: int,
                 expires_at: int | None) -> None:
    with tx(conn):
        conn.execute(
            "INSERT INTO clips(id, channel_id, channel_name, kind, status, window_start_ms, "
            "window_end_ms, reasons, codec, width, height, sample_rate, bytes, created_at, "
            "expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (clip_id, channel_id, channel_name, kind, status, window_start_ms, window_end_ms,
             json.dumps(reasons, ensure_ascii=False), codec, width, height, sample_rate, bytes_,
             now_ms(), expires_at))


def clips_get(conn: sqlite3.Connection, clip_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    return _clip_out(r) if r else None


def clips_list(conn: sqlite3.Connection, statuses: list[str] | None = None,
               limit: int = 500) -> list[dict[str, Any]]:
    if statuses:
        marks = ",".join("?" * len(statuses))
        rows = conn.execute(f"SELECT * FROM clips WHERE status IN ({marks}) "
                            "ORDER BY created_at DESC LIMIT ?", (*statuses, limit))
    else:
        rows = conn.execute("SELECT * FROM clips ORDER BY created_at DESC LIMIT ?", (limit,))
    return [_clip_out(r) for r in rows]


def clips_update(conn: sqlite3.Connection, clip_id: str, **fields: Any) -> None:
    unknown = set(fields) - set(CLIP_UPDATABLE)
    if unknown:
        raise ValueError(f"неизвестные поля: {sorted(unknown)}")
    if not fields:
        return
    values = [int(v) if isinstance(v, bool) else v for v in fields.values()]
    assignments = ", ".join(f"{k} = ?" for k in fields)  # имена полей — из белого списка
    with tx(conn):
        conn.execute(f"UPDATE clips SET {assignments} WHERE id = ?", (*values, clip_id))


def clips_bump_revision(conn: sqlite3.Connection, clip_id: str, expected: int,
                        subs_edited: bool) -> int | None:
    """Новая ревизия проекта или `None`, если `expected` устарела."""
    with tx(conn):
        cur = conn.execute(
            "UPDATE clips SET revision = revision + 1, subs_edited = MAX(subs_edited, ?) "
            "WHERE id = ? AND revision = ?", (int(subs_edited), clip_id, expected))
        if cur.rowcount == 0:
            return None
    return expected + 1


def clips_delete(conn: sqlite3.Connection, clip_id: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
    return cur.rowcount > 0


def clips_total_bytes(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(SUM(bytes), 0) FROM clips").fetchone()[0])


def assets_total_bytes(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(SUM(bytes), 0) FROM assets").fetchone()[0])


# --- jobs -------------------------------------------------------------------------

def _job_out(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["payload"] = json.loads(d["payload"])
    return d


def jobs_insert(conn: sqlite3.Connection, *, job_id: str, kind: str, clip_id: str | None,
                payload: dict[str, Any], priority: int) -> None:
    with tx(conn):
        conn.execute(
            "INSERT INTO jobs(id, kind, clip_id, payload, priority, status, created_at) "
            "VALUES(?,?,?,?,?, 'queued', ?)",
            (job_id, kind, clip_id, json.dumps(payload, ensure_ascii=False), priority,
             now_ms()))


def jobs_get(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job_out(r) if r else None


def jobs_list(conn: sqlite3.Connection, *, statuses: list[str] | None = None,
              clip_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    where, args = [], []
    if statuses:
        where.append(f"status IN ({','.join('?' * len(statuses))})")
        args += statuses
    if clip_id is not None:
        where.append("clip_id = ?")
        args.append(clip_id)
    sql = "SELECT * FROM jobs" + (f" WHERE {' AND '.join(where)}" if where else "")
    sql += " ORDER BY created_at DESC LIMIT ?"
    return [_job_out(r) for r in conn.execute(sql, (*args, limit))]


def jobs_set_status(conn: sqlite3.Connection, job_id: str, status: str, *,
                    error: str | None = None, progress: float | None = None,
                    payload: dict[str, Any] | None = None) -> None:
    now = now_ms()
    sets = ["status = ?"]
    args: list[Any] = [status]
    if status == "running":
        sets.append("started_at = ?")
        args.append(now)
    if status in ("done", "failed", "cancelled"):
        sets.append("finished_at = ?")
        args.append(now)
    if error is not None:
        sets.append("error = ?")
        args.append(error)
    if progress is not None:
        sets.append("progress = ?")
        args.append(progress)
    if payload is not None:
        sets.append("payload = ?")
        args.append(json.dumps(payload, ensure_ascii=False))
    with tx(conn):
        conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", (*args, job_id))


def jobs_recover(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """После перезапуска: превью отменяются, остальные незавершённые — снова в очередь."""
    with tx(conn):
        conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? "
                     "WHERE kind = 'preview' AND status IN ('queued', 'running')", (now_ms(),))
        conn.execute("UPDATE jobs SET status = 'queued', progress = 0, started_at = NULL "
                     "WHERE status = 'running'")
    return [_job_out(r) for r in conn.execute(
        "SELECT * FROM jobs WHERE status = 'queued' ORDER BY priority, created_at")]


# --- exports ----------------------------------------------------------------------

def exports_insert(conn: sqlite3.Connection, *, clip_id: str, path: str, encoder: str,
                   seed: int, uniq_values: dict[str, Any], edl: dict[str, Any]) -> int:
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO exports(clip_id, path, encoder, seed, uniq_values, edl, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (clip_id, path, encoder, seed, json.dumps(uniq_values), json.dumps(edl),
             now_ms()))
    return int(cur.lastrowid or 0)


def exports_get(conn: sqlite3.Connection, export_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT id, clip_id, path, encoder, seed, created_at FROM exports "
                     "WHERE id = ?", (export_id,)).fetchone()
    return _row(r)


def exports_of_clip(conn: sqlite3.Connection, clip_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT id, clip_id, path, encoder, seed, created_at FROM exports WHERE clip_id = ? "
        "ORDER BY created_at DESC", (clip_id,))]


# --- assets -----------------------------------------------------------------------

ASSET_FIELDS = ("kind", "ext", "orig_name", "bytes", "duration_ms", "width", "height",
                "font_family", "normalized")


def _asset_out(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["normalized"] = bool(d["normalized"])
    return d


def assets_insert(conn: sqlite3.Connection, *, sha256: str, kind: str, ext: str,
                  orig_name: str, bytes_: int, duration_ms: int | None = None,
                  width: int | None = None, height: int | None = None,
                  font_family: str | None = None) -> bool:
    """Добавить ассет; False — такой уже есть (тот же хэш)."""
    with tx(conn):
        cur = conn.execute(
            "INSERT OR IGNORE INTO assets(sha256, kind, ext, orig_name, bytes, duration_ms, "
            "width, height, font_family, normalized, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,0,?)",
            (sha256, kind, ext, orig_name, bytes_, duration_ms, width, height, font_family,
             now_ms()))
    return cur.rowcount > 0


def assets_get(conn: sqlite3.Connection, sha256: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM assets WHERE sha256 = ?", (sha256,)).fetchone()
    return _asset_out(r) if r else None


def assets_many(conn: sqlite3.Connection, shas: list[str]) -> dict[str, dict[str, Any]]:
    if not shas:
        return {}
    rows = conn.execute(f"SELECT * FROM assets WHERE sha256 IN ({','.join('?' * len(shas))})",
                        shas)
    return {r["sha256"]: _asset_out(r) for r in rows}


def assets_list(conn: sqlite3.Connection, kind: str | None = None) -> list[dict[str, Any]]:
    if kind:
        rows = conn.execute("SELECT * FROM assets WHERE kind = ? ORDER BY created_at DESC",
                            (kind,))
    else:
        rows = conn.execute("SELECT * FROM assets ORDER BY created_at DESC")
    return [_asset_out(r) for r in rows]


def assets_set_normalized(conn: sqlite3.Connection, sha256: str, value: bool) -> None:
    with tx(conn):
        conn.execute("UPDATE assets SET normalized = ? WHERE sha256 = ?",
                     (int(value), sha256))


def assets_delete(conn: sqlite3.Connection, sha256: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM assets WHERE sha256 = ?", (sha256,))
    return cur.rowcount > 0


# --- templates --------------------------------------------------------------------

def _template_out(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["body"] = json.loads(d["body"])
    return d


def templates_list(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_template_out(r) for r in conn.execute(
        "SELECT * FROM templates ORDER BY origin = 'builtin' DESC, name")]


def templates_get(conn: sqlite3.Connection, template_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
    return _template_out(r) if r else None


def templates_upsert(conn: sqlite3.Connection, *, template_id: str, name: str,
                     body: dict[str, Any], origin: str) -> None:
    now = now_ms()
    with tx(conn):
        conn.execute(
            "INSERT INTO templates(id, name, body, origin, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "body = excluded.body, updated_at = excluded.updated_at",
            (template_id, name, json.dumps(body, ensure_ascii=False), origin, now, now))


def templates_delete(conn: sqlite3.Connection, template_id: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM templates WHERE id = ? AND origin != 'builtin'",
                           (template_id,))
    return cur.rowcount > 0
