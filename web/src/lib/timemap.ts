// Повторяет `src/streamer/timebase.py`: время клипа ↔ время потока.

import type { TimeMapData } from "../api/types";

/** Всегда определено: вне клипа — продолжение крайнего куска. */
export function clipToStream(tm: TimeMapData, clipMs: number): number {
  let piece = tm.pieces[0];
  for (const p of tm.pieces) {
    if (p.clip_ms <= clipMs) piece = p;
    else break;
  }
  if (!piece) return clipMs;
  return piece.stream_ms + (clipMs - piece.clip_ms);
}

/** `null`, если время потока попадает в пропуск или вне клипа. */
export function streamToClip(tm: TimeMapData, streamMs: number): number | null {
  const last = tm.pieces.length - 1;
  for (const [i, p] of tm.pieces.entries()) {
    const end = p.stream_ms + p.duration_ms;
    if ((p.stream_ms <= streamMs && streamMs < end) || (i === last && streamMs === end)) {
      return p.clip_ms + (streamMs - p.stream_ms);
    }
  }
  return null;
}

export function durationMs(tm: TimeMapData): number {
  const last = tm.pieces[tm.pieces.length - 1];
  return last ? last.clip_ms + last.duration_ms : 0;
}

export function formatMs(ms: number): string {
  const total = Math.max(0, Math.round(ms / 100)) / 10;
  const m = Math.floor(total / 60);
  const s = total - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

export function formatClock(utcMs: number): string {
  return new Date(utcMs).toLocaleTimeString("ru-RU");
}
