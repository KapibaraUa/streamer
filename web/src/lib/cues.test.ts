import { describe, expect, it } from "vitest";

import { addCue, cueAt, mergeWithNext, splitCue, updateCue } from "./cues";

const base = [
  { start_ms: 1000, end_ms: 3000, text: "раз два три четыре" },
  { start_ms: 3500, end_ms: 4000, text: "пять" },
];

describe("cues", () => {
  it("adds before the next cue and keeps order", () => {
    const out = addCue(base, 0, 10_000);
    expect(out[0]).toEqual({ start_ms: 0, end_ms: 1000, text: "" });
    expect(addCue(base, 9_950, 10_000).at(-1)).toEqual({ start_ms: 9_900, end_ms: 10_000, text: "" });
  });

  it("splits by time share and merges back", () => {
    const split = splitCue(base, 0, 2000);
    expect(split.slice(0, 2).map((c) => c.text)).toEqual(["раз два", "три четыре"]);
    expect(mergeWithNext(split, 0)[0]).toEqual(base[0]);
    expect(splitCue(base, 0, 1050)).toBe(base); // слишком близко к краю
  });

  it("updates with clamping and reorders", () => {
    const out = updateCue(base, 1, { start_ms: 500, end_ms: 400 });
    expect(out[0]).toEqual({ start_ms: 500, end_ms: 600, text: "пять" });
    expect(cueAt(base, 3600)).toBe(1);
    expect(cueAt(base, 3200)).toBe(-1);
  });
});
