import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { Clip, Project } from "../api/types";

const { mockApi } = vi.hoisted(() => ({
  mockApi: {
    getClip: vi.fn(),
    getProject: vi.fn(),
    putProject: vi.fn(),
  },
}));

vi.mock("../api/client", async (orig) => {
  const real = await orig<typeof import("../api/client")>();
  return { ...real, api: mockApi };
});

import { AUTOSAVE_MS, useEditor } from "./editor";

function project(inMs = 0): Project {
  return {
    edl_version: 1,
    canvas: { w: 1080, h: 1920, fps: 60 },
    source: { clip_id: "c1", in_ms: inMs, out_ms: 10_000, crop: { x: 0, y: 0, w: 1920, h: 1080 } },
    layout: { preset: "full", main_height_ratio: 0.5 },
    background: null,
    music: null,
    banner: null,
    subtitles: {
      style: {
        font: null, size_px: 72, primary: "#FFFFFF", outline: "#000000", outline_px: 6,
        margin_v_px: 700, max_chars_per_line: 24, uppercase: false,
      },
      cues: [],
    },
    filters: { sharpen: 0, saturation: 1, contrast: 1, brightness: 0 },
    uniq: { profile: "off", seed: null },
  };
}

const clip = { id: "c1", revision: 0 } as Clip;
const setIn = (ms: number) => (p: Project) => ({ ...p, source: { ...p.source, in_ms: ms } });

beforeEach(async () => {
  vi.useFakeTimers();
  mockApi.getClip.mockResolvedValue(clip);
  mockApi.getProject.mockResolvedValue({ revision: 3, project: project() });
  mockApi.putProject.mockImplementation((_id: string, rev: number, p: Project) =>
    Promise.resolve({ revision: rev + 1, project: p }));
  await useEditor.getState().load("c1");
});

afterEach(() => {
  useEditor.getState().reset();
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("editor store", () => {
  it("отмена и повтор", () => {
    const s = useEditor.getState;
    s().edit(setIn(1000));
    s().edit(setIn(2000));
    expect(s().project?.source.in_ms).toBe(2000);
    s().undo();
    expect(s().project?.source.in_ms).toBe(1000);
    s().undo();
    s().undo(); // истории больше нет
    expect(s().project?.source.in_ms).toBe(0);
    s().redo();
    expect(s().project?.source.in_ms).toBe(1000);
    s().edit(setIn(5000));
    expect(s().future).toEqual([]);
  });

  it("автосохранение через секунду после последней правки", async () => {
    const s = useEditor.getState;
    s().edit(setIn(1000));
    await vi.advanceTimersByTimeAsync(AUTOSAVE_MS - 100);
    s().edit(setIn(2000));
    await vi.advanceTimersByTimeAsync(AUTOSAVE_MS - 100);
    expect(mockApi.putProject).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(200);
    expect(mockApi.putProject).toHaveBeenCalledTimes(1);
    expect(mockApi.putProject.mock.calls[0]?.[1]).toBe(3);
    expect(s().revision).toBe(4);
    expect(s().dirty).toBe(false);
  });

  it("409 stale — перезагрузка проекта с предупреждением", async () => {
    const s = useEditor.getState;
    mockApi.putProject.mockRejectedValueOnce(new ApiError(409, { error: "stale", message: "x" }));
    mockApi.getProject.mockResolvedValueOnce({ revision: 7, project: project(4000) });
    s().edit(setIn(1000));
    await s().saveNow();
    expect(s().revision).toBe(7);
    expect(s().project?.source.in_ms).toBe(4000);
    expect(s().dirty).toBe(false);
    expect(s().notice).toMatch(/другой вкладке/);
  });

  it("clip_updated: без правок — перезагрузка, с правками — уведомление", async () => {
    const s = useEditor.getState;
    mockApi.getProject.mockResolvedValueOnce({ revision: 9, project: project(3000) });
    s().onClipUpdated(clip);
    await vi.runAllTicks();
    await Promise.resolve();
    await Promise.resolve();
    expect(s().revision).toBe(9);

    s().edit(setIn(1000));
    s().onClipUpdated(clip);
    expect(s().notice).not.toBeNull();
    expect(s().project?.source.in_ms).toBe(1000);
  });
});
