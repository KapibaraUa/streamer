import { describe, expect, it } from "vitest";

import type { Project } from "../api/types";
import { applyTemplate, centerCrop, extractTemplate, mainAspect } from "./template";

function project(): Project {
  return {
    edl_version: 1,
    canvas: { w: 1080, h: 1920, fps: 30 },
    source: { clip_id: "c", in_ms: 1000, out_ms: 9000, crop: { x: 0, y: 0, w: 1920, h: 1080 } },
    layout: { preset: "full", main_height_ratio: 0.5 },
    background: null,
    music: null,
    banner: null,
    subtitles: {
      style: {
        font: null, size_px: 72, primary: "#FFFFFF", outline: "#000000", outline_px: 6,
        margin_v_px: 700, max_chars_per_line: 24, uppercase: false,
      },
      cues: [{ start_ms: 1000, end_ms: 2000, text: "привет" }],
    },
    filters: { sharpen: 0, saturation: 1, contrast: 1, brightness: 0 },
    uniq: { profile: "off", seed: 5 },
  };
}

describe("template", () => {
  it("round-trips without source, cues and seed", () => {
    const p = project();
    p.layout = { preset: "split_top_bottom", main_height_ratio: 0.6 };
    const body = extractTemplate(p);
    expect("source" in body).toBe(false);
    expect(body.subtitles).toEqual({ style: p.subtitles.style });
    expect(body.uniq.seed).toBeNull();

    const other = project();
    other.source.in_ms = 3000;
    other.canvas.fps = 60;
    const applied = applyTemplate(other, body);
    expect(applied.layout.preset).toBe("split_top_bottom");
    expect(applied.source).toBe(other.source);
    expect(applied.canvas.fps).toBe(60);
    expect(applied.subtitles.cues).toBe(other.subtitles.cues);
  });

  it("center crop keeps area aspect and even sizes", () => {
    expect(centerCrop(1920, 1080, 1080 / 1920)).toEqual({ x: 656, y: 0, w: 608, h: 1080 });
    expect(centerCrop(1920, 1080, 1080 / 960)).toEqual({ x: 352, y: 0, w: 1214, h: 1080 });
    const p = project();
    p.layout = { preset: "split_top_bottom", main_height_ratio: 0.5 };
    expect(mainAspect(p)).toBeCloseTo(1.125);
  });
});
