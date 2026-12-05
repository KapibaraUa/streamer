// Шаблон ↔ проект: те же правила, что `Template.apply_to` и `Project.extract_template`.

import type { Crop, Project, TemplateBody } from "../api/types";

/** Применить шаблон: всё, кроме исходника, частоты кадров и реплик, берётся из шаблона. */
export function applyTemplate(project: Project, body: TemplateBody): Project {
  return {
    ...structuredClone(body),
    canvas: project.canvas,
    source: project.source,
    subtitles: { style: structuredClone(body.subtitles.style), cues: project.subtitles.cues },
    uniq: { ...body.uniq, seed: null },
  };
}

/** Сохранить как шаблон: всё, кроме `source` и реплик (кроп остаётся в проекте). */
export function extractTemplate(project: Project): TemplateBody {
  const { source: _source, subtitles, ...rest } = structuredClone(project);
  void _source;
  return { ...rest, subtitles: { style: subtitles.style }, uniq: { ...rest.uniq, seed: null } };
}

const even = (v: number) => Math.max(0, Math.floor(v / 2) * 2);

/** Кроп источника под область раскладки: по центру, с пропорцией области. */
export function centerCrop(width: number, height: number, aspect: number): Crop {
  let w = width;
  let h = Math.round(width / aspect);
  if (h > height) {
    h = height;
    w = Math.round(height * aspect);
  }
  w = Math.max(2, even(w));
  h = Math.max(2, even(h));
  return { x: even((width - w) / 2), y: even((height - h) / 2), w, h };
}

/** Пропорция (ширина/высота) области основного видео для раскладки. */
export function mainAspect(project: Project): number {
  const { preset, main_height_ratio: r } = project.layout;
  return preset === "full" ? 1080 / 1920 : 1080 / (1920 * r);
}
