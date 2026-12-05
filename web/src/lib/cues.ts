// Операции над репликами субтитров (время — мс клипа).

import type { Cue } from "../api/types";

export const MAX_TEXT = 200;
export const MIN_CUE_MS = 100;

const sorted = (cues: Cue[]) => [...cues].sort((a, b) => a.start_ms - b.start_ms);

export function addCue(cues: Cue[], at: number, limit: number): Cue[] {
  const start = Math.max(0, Math.min(at, limit - MIN_CUE_MS));
  const next = cues.find((c) => c.start_ms > start);
  const end = Math.min(start + 2000, next ? next.start_ms : limit, limit);
  return sorted([...cues, { start_ms: start, end_ms: Math.max(end, start + MIN_CUE_MS), text: "" }]);
}

export function updateCue(cues: Cue[], i: number, patch: Partial<Cue>): Cue[] {
  const old = cues[i];
  if (!old) return cues;
  const c: Cue = { ...old, ...patch };
  c.text = c.text.slice(0, MAX_TEXT);
  c.start_ms = Math.max(0, Math.round(c.start_ms));
  c.end_ms = Math.max(c.start_ms + MIN_CUE_MS, Math.round(c.end_ms));
  return sorted(cues.map((x, j) => (j === i ? c : x)));
}

export function removeCue(cues: Cue[], i: number): Cue[] {
  return cues.filter((_, j) => j !== i);
}

/** Разбить реплику в точке `at`: слова делятся пропорционально времени. */
export function splitCue(cues: Cue[], i: number, at: number): Cue[] {
  const c = cues[i];
  if (!c || at - c.start_ms < MIN_CUE_MS || c.end_ms - at < MIN_CUE_MS) return cues;
  const words = c.text.split(/\s+/).filter(Boolean);
  const k = Math.round((words.length * (at - c.start_ms)) / (c.end_ms - c.start_ms));
  const left: Cue = { start_ms: c.start_ms, end_ms: at, text: words.slice(0, k).join(" ") };
  const right: Cue = { start_ms: at, end_ms: c.end_ms, text: words.slice(k).join(" ") };
  return [...cues.slice(0, i), left, right, ...cues.slice(i + 1)];
}

export function mergeWithNext(cues: Cue[], i: number): Cue[] {
  const a = cues[i];
  const b = cues[i + 1];
  if (!a || !b) return cues;
  const merged: Cue = {
    start_ms: a.start_ms,
    end_ms: Math.max(a.end_ms, b.end_ms),
    text: `${a.text} ${b.text}`.trim().slice(0, MAX_TEXT),
  };
  return [...cues.slice(0, i), merged, ...cues.slice(i + 2)];
}

export function cueAt(cues: Cue[], at: number): number {
  return cues.findIndex((c) => c.start_ms <= at && at < c.end_ms);
}
