import { describe, expect, it } from "vitest";

import type { TimeMapData } from "../api/types";
import { clipToStream, durationMs, formatMs, streamToClip } from "./timemap";

const T0 = 1_796_422_724_000;
const tm: TimeMapData = {
  pieces: [
    { clip_ms: 0, stream_ms: T0, duration_ms: 4000 },
    { clip_ms: 4000, stream_ms: T0 + 34_000, duration_ms: 4000 },
  ],
  gaps: [{ clip_ms: 4000, stream_ms_from: T0 + 4000, stream_ms_to: T0 + 34_000, reason: "ad" }],
  time_approx: false,
};

describe("timemap", () => {
  it("переводит время клипа во время потока через пропуск", () => {
    expect(clipToStream(tm, 0)).toBe(T0);
    expect(clipToStream(tm, 3999)).toBe(T0 + 3999);
    expect(clipToStream(tm, 4000)).toBe(T0 + 34_000);
    expect(clipToStream(tm, -100)).toBe(T0 - 100);
  });

  it("обратный перевод: пропуск и вне клипа — null", () => {
    expect(streamToClip(tm, T0 + 1000)).toBe(1000);
    expect(streamToClip(tm, T0 + 10_000)).toBeNull();
    expect(streamToClip(tm, T0 + 35_000)).toBe(5000);
    expect(streamToClip(tm, T0 + 38_000)).toBe(8000);
    expect(streamToClip(tm, T0 + 38_001)).toBeNull();
  });

  it("длительность и формат", () => {
    expect(durationMs(tm)).toBe(8000);
    expect(formatMs(65_400)).toBe("1:05.4");
  });
});
