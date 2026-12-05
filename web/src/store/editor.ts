// Состояние редактора: проект, отмена/повтор, автосохранение.
// Снимок, превью и экспорт — в компонентах SnapshotView и RenderBar.

import { create } from "zustand";

import { api, ApiError } from "../api/client";
import type { Clip, Project } from "../api/types";

export const HISTORY_LIMIT = 100;
export const AUTOSAVE_MS = 1000;

export interface EditorState {
  clipId: string | null;
  clip: Clip | null;
  project: Project | null;
  revision: number;
  past: Project[];
  future: Project[];
  dirty: boolean;
  saving: boolean;
  error: string | null;
  notice: string | null;

  load: (clipId: string) => Promise<void>;
  edit: (fn: (p: Project) => Project) => void;
  undo: () => void;
  redo: () => void;
  saveNow: () => Promise<void>;
  onClipUpdated: (clip: Clip) => void;
  dismissNotice: () => void;
  reset: () => void;
}

let timer: ReturnType<typeof setTimeout> | null = null;
let inflight: Promise<void> | null = null;

function clearTimer(): void {
  if (timer !== null) clearTimeout(timer);
  timer = null;
}

const initial = {
  clipId: null,
  clip: null,
  project: null,
  revision: 0,
  past: [],
  future: [],
  dirty: false,
  saving: false,
  error: null,
  notice: null,
};

export const useEditor = create<EditorState>()((set, get) => {
  function schedule(): void {
    clearTimer();
    timer = setTimeout(() => {
      timer = null;
      void get().saveNow();
    }, AUTOSAVE_MS);
  }

  async function reload(notice: string | null): Promise<void> {
    const id = get().clipId;
    if (!id) return;
    const [clip, env] = await Promise.all([api.getClip(id), api.getProject(id)]);
    if (get().clipId !== id) return;
    clearTimer();
    set({ clip, project: env.project, revision: env.revision, dirty: false, past: [], future: [],
          notice });
  }

  async function doSave(): Promise<void> {
    const { clipId, project, revision, dirty } = get();
    if (!clipId || !project || !dirty) return;
    set({ saving: true });
    try {
      const env = await api.putProject(clipId, revision, project);
      if (get().clipId !== clipId) return;
      // Пока шёл запрос, могли появиться новые правки: они остаются несохранёнными.
      const changedMeanwhile = get().project !== project;
      set({ revision: env.revision, dirty: changedMeanwhile, error: null });
      if (changedMeanwhile) schedule();
    } catch (e) {
      if (e instanceof ApiError && e.code === "stale") {
        await reload("Проект изменён в другой вкладке — загружена новая версия.");
      } else {
        set({ error: e instanceof Error ? e.message : String(e) });
      }
    } finally {
      set({ saving: false });
    }
  }

  return {
    ...initial,

    load: async (clipId) => {
      clearTimer();
      set({ ...initial, clipId });
      try {
        await reload(null);
      } catch (e) {
        set({ error: e instanceof Error ? e.message : String(e) });
      }
    },

    edit: (fn) => {
      const { project, past } = get();
      if (!project) return;
      const next = fn(project);
      if (next === project) return;
      set({ project: next, past: [...past, project].slice(-HISTORY_LIMIT), future: [],
            dirty: true });
      schedule();
    },

    undo: () => {
      const { project, past, future } = get();
      const prev = past[past.length - 1];
      if (!project || !prev) return;
      set({ project: prev, past: past.slice(0, -1), future: [project, ...future], dirty: true });
      schedule();
    },

    redo: () => {
      const { project, past, future } = get();
      const next = future[0];
      if (!project || !next) return;
      set({ project: next, past: [...past, project], future: future.slice(1), dirty: true });
      schedule();
    },

    saveNow: async () => {
      clearTimer();
      while (inflight) await inflight;
      inflight = doSave();
      try {
        await inflight;
      } finally {
        inflight = null;
      }
    },

    onClipUpdated: (clip) => {
      if (clip.id !== get().clipId) return;
      if (!get().dirty) {
        void reload(null);
      } else {
        set({ clip, notice: "Клип обновился (например, готова расшифровка). Сохраните правки." });
      }
    },

    dismissNotice: () => set({ notice: null }),

    reset: () => {
      clearTimer();
      set({ ...initial });
    },
  };
});
