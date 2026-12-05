import { useState, type ReactNode } from "react";

import { api } from "../api/client";
import type { Asset, AssetKind, Clip, Project, TemplateRow } from "../api/types";
import { applyTemplate, centerCrop, extractTemplate, mainAspect } from "../lib/template";
import page from "../pages/Pages.module.css";
import styles from "./Editor.module.css";

interface Props {
  clip: Clip;
  project: Project;
  assets: Asset[];
  templates: TemplateRow[];
  edit: (fn: (p: Project) => Project) => void;
  onTemplatesChanged: () => void;
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const even = (v: number) => Math.floor(v / 2) * 2;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className={styles.section} open>
      <summary>{title}</summary>
      <div className={styles.sectionBody}>{children}</div>
    </details>
  );
}

function Num(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  scale?: number;
  onChange: (v: number) => void;
}) {
  const { label, value, min, max, step = 1, scale = 1, onChange } = props;
  return (
    <label className={styles.field}>
      <span>{label}</span>
      <input
        type="number"
        min={min / scale}
        max={max / scale}
        step={step}
        value={Number((value / scale).toFixed(3))}
        onChange={(e) => {
          if (e.target.value === "") return;
          onChange(clamp(Number(e.target.value) * scale, min, max));
        }}
      />
    </label>
  );
}

function Slider(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  onChange: (v: number) => void;
}) {
  const { label, value, min, max, step, onChange } = props;
  return (
    <label className={styles.field}>
      <span>
        {label} <span className={styles.caption}>{value.toFixed(2)}</span>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
      />
    </label>
  );
}

function AssetSelect(props: {
  assets: Asset[];
  kind: AssetKind;
  value: string | null;
  none: string;
  onChange: (ref: string | null) => void;
}) {
  const { assets, kind, value, none, onChange } = props;
  const items = assets.filter((a) => a.kind === kind);
  const known = value === null || items.some((a) => a.ref === value);
  return (
    <select value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">{none}</option>
      {!known && <option value={value ?? ""}>нет в библиотеке</option>}
      {items.map((a) => (
        <option key={a.sha256} value={a.ref}>
          {a.font_family ?? a.orig_name}
          {kind === "video" && !a.normalized ? " (готовится…)" : ""}
        </option>
      ))}
    </select>
  );
}

/** Шаблон, раскладка, кроп, ассеты, стиль субтитров, фильтры. */
export default function TemplatePanel({
  clip,
  project,
  assets,
  templates,
  edit,
  onTemplatesChanged,
}: Props) {
  const [chosen, setChosen] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const set = <K extends keyof Project>(key: K, value: Project[K]) =>
    edit((p) => ({ ...p, [key]: value }));
  const srcW = clip.width ?? 1920;
  const srcH = clip.height ?? 1080;
  const crop = project.source.crop;
  const setCrop = (patch: Partial<typeof crop>) =>
    edit((p) => {
      const c = { ...p.source.crop, ...patch };
      c.w = clamp(even(c.w), 64, even(srcW));
      c.h = clamp(even(c.h), 64, even(srcH));
      c.x = clamp(even(c.x), 0, even(srcW - c.w));
      c.y = clamp(even(c.y), 0, even(srcH - c.h));
      return { ...p, source: { ...p.source, crop: c } };
    });
  const style = project.subtitles.style;
  const setStyle = (patch: Partial<typeof style>) =>
    edit((p) => ({ ...p, subtitles: { ...p.subtitles, style: { ...p.subtitles.style, ...patch } } }));
  const split = project.layout.preset !== "full";
  const lenMs = project.source.out_ms - project.source.in_ms;

  async function saveAsTemplate() {
    const name = window.prompt("Название шаблона")?.trim();
    if (!name) return;
    try {
      await api.createTemplate(name, extractTemplate(project));
      setStatus(`Шаблон «${name}» сохранён`);
      onTemplatesChanged();
    } catch (e) {
      setStatus(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className={styles.panel}>
      <Section title="Шаблон">
        <div className={styles.row}>
          <select value={chosen} onChange={(e) => setChosen(e.target.value)}>
            <option value="">— выберите —</option>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
                {t.is_default ? " (по умолчанию)" : ""}
              </option>
            ))}
          </select>
          <button
            className={page.button}
            disabled={!chosen}
            onClick={() => {
              const t = templates.find((x) => x.id === chosen);
              if (t) edit((p) => applyTemplate(p, t.body));
            }}
          >
            Применить
          </button>
        </div>
        <button className={page.button} onClick={() => void saveAsTemplate()}>
          Сохранить как шаблон
        </button>
        {status && <div className={styles.caption}>{status}</div>}
      </Section>

      <Section title="Раскладка">
        <select
          value={project.layout.preset}
          onChange={(e) =>
            set("layout", { ...project.layout, preset: e.target.value as Project["layout"]["preset"] })
          }
        >
          <option value="full">Весь экран</option>
          <option value="split_top_bottom">Стрим сверху, фон снизу</option>
          <option value="split_bottom_top">Фон сверху, стрим снизу</option>
        </select>
        {split && (
          <Slider
            label="Доля стрима"
            value={project.layout.main_height_ratio}
            min={0.3}
            max={0.7}
            step={0.05}
            onChange={(v) => set("layout", { ...project.layout, main_height_ratio: v })}
          />
        )}
      </Section>

      <Section title="Кадрирование исходника">
        <div className={styles.row}>
          <button className={page.button} onClick={() => setCrop({ x: 0, y: 0, w: srcW, h: srcH })}>
            Весь кадр
          </button>
          <button
            className={page.button}
            onClick={() => setCrop(centerCrop(srcW, srcH, mainAspect(project)))}
          >
            По центру под область
          </button>
        </div>
        <div className={styles.grid2}>
          <Num label="X" value={crop.x} min={0} max={srcW} step={2} onChange={(x) => setCrop({ x })} />
          <Num label="Y" value={crop.y} min={0} max={srcH} step={2} onChange={(y) => setCrop({ y })} />
          <Num label="Ширина" value={crop.w} min={64} max={srcW} step={2} onChange={(w) => setCrop({ w })} />
          <Num label="Высота" value={crop.h} min={64} max={srcH} step={2} onChange={(h) => setCrop({ h })} />
        </div>
      </Section>

      {split && (
        <Section title="Фоновое видео">
          <AssetSelect
            assets={assets}
            kind="video"
            value={project.background?.asset ?? null}
            none="без фона"
            onChange={(ref) =>
              set("background", ref ? { asset: ref, start_ms: project.background?.start_ms ?? 0, mode: "loop" } : null)
            }
          />
          {project.background && (
            <Num
              label="Начать фон с, с"
              value={project.background.start_ms}
              min={0}
              max={3_600_000}
              step={0.5}
              scale={1000}
              onChange={(v) => set("background", { ...project.background!, start_ms: Math.round(v) })}
            />
          )}
        </Section>
      )}

      <Section title="Музыка">
        <AssetSelect
          assets={assets}
          kind="audio"
          value={project.music?.asset ?? null}
          none="без музыки"
          onChange={(ref) =>
            set(
              "music",
              ref
                ? {
                    asset: ref,
                    start_ms: project.music?.start_ms ?? 0,
                    gain_db: project.music?.gain_db ?? -18,
                    duck_under_speech: project.music?.duck_under_speech ?? true,
                  }
                : null,
            )
          }
        />
        {project.music && (
          <>
            <Slider
              label="Громкость, дБ"
              value={project.music.gain_db}
              min={-40}
              max={6}
              step={1}
              onChange={(v) => set("music", { ...project.music!, gain_db: v })}
            />
            <Num
              label="Начать музыку с, с"
              value={project.music.start_ms}
              min={0}
              max={3_600_000}
              step={0.5}
              scale={1000}
              onChange={(v) => set("music", { ...project.music!, start_ms: Math.round(v) })}
            />
            <label className={styles.check}>
              <input
                type="checkbox"
                checked={project.music.duck_under_speech}
                onChange={(e) => set("music", { ...project.music!, duck_under_speech: e.target.checked })}
              />
              Приглушать под речью
            </label>
          </>
        )}
      </Section>

      <Section title="Баннер">
        <AssetSelect
          assets={assets}
          kind="image"
          value={project.banner?.asset ?? null}
          none="без баннера"
          onChange={(ref) =>
            set(
              "banner",
              ref
                ? project.banner
                  ? { ...project.banner, asset: ref }
                  : { asset: ref, x: 90, y: 1500, w: 900, from_ms: 0, to_ms: null }
                : null,
            )
          }
        />
        {project.banner && (
          <div className={styles.grid2}>
            <Num
              label="X"
              value={project.banner.x}
              min={0}
              max={1080 - project.banner.w}
              onChange={(x) => set("banner", { ...project.banner!, x })}
            />
            <Num
              label="Y"
              value={project.banner.y}
              min={0}
              max={1920}
              onChange={(y) => set("banner", { ...project.banner!, y })}
            />
            <Num
              label="Ширина"
              value={project.banner.w}
              min={100}
              max={1080}
              onChange={(w) =>
                set("banner", { ...project.banner!, w, x: Math.min(project.banner!.x, 1080 - w) })
              }
            />
            <Num
              label="Показать с, с"
              value={project.banner.from_ms}
              min={0}
              max={lenMs}
              step={0.5}
              scale={1000}
              onChange={(v) => set("banner", { ...project.banner!, from_ms: Math.round(v), to_ms: null })}
            />
          </div>
        )}
      </Section>

      <Section title="Стиль субтитров">
        <AssetSelect
          assets={assets}
          kind="font"
          value={style.font}
          none="встроенный шрифт"
          onChange={(font) => setStyle({ font })}
        />
        <div className={styles.grid2}>
          <Num label="Размер" value={style.size_px} min={24} max={160} onChange={(size_px) => setStyle({ size_px })} />
          <Num label="Обводка" value={style.outline_px} min={0} max={20} onChange={(outline_px) => setStyle({ outline_px })} />
          <Num
            label="Отступ снизу"
            value={style.margin_v_px}
            min={0}
            max={1920}
            step={10}
            onChange={(margin_v_px) => setStyle({ margin_v_px })}
          />
          <Num
            label="Символов в строке"
            value={style.max_chars_per_line}
            min={8}
            max={40}
            onChange={(max_chars_per_line) => setStyle({ max_chars_per_line })}
          />
          <label className={styles.field}>
            <span>Цвет текста</span>
            <input type="color" value={style.primary} onChange={(e) => setStyle({ primary: e.target.value.toUpperCase() })} />
          </label>
          <label className={styles.field}>
            <span>Цвет обводки</span>
            <input type="color" value={style.outline} onChange={(e) => setStyle({ outline: e.target.value.toUpperCase() })} />
          </label>
        </div>
        <label className={styles.check}>
          <input type="checkbox" checked={style.uppercase} onChange={(e) => setStyle({ uppercase: e.target.checked })} />
          ЗАГЛАВНЫМИ
        </label>
      </Section>

      <Section title="Фильтры">
        <Slider label="Резкость" value={project.filters.sharpen} min={0} max={1} step={0.05}
          onChange={(v) => set("filters", { ...project.filters, sharpen: v })} />
        <Slider label="Насыщенность" value={project.filters.saturation} min={0.5} max={1.5} step={0.05}
          onChange={(v) => set("filters", { ...project.filters, saturation: v })} />
        <Slider label="Контраст" value={project.filters.contrast} min={0.5} max={1.5} step={0.05}
          onChange={(v) => set("filters", { ...project.filters, contrast: v })} />
        <Slider label="Яркость" value={project.filters.brightness} min={-0.2} max={0.2} step={0.01}
          onChange={(v) => set("filters", { ...project.filters, brightness: v })} />
      </Section>

      <Section title="Уникализация">
        <select value={project.uniq.profile} disabled>
          <option value="off">Выключена</option>
        </select>
        <div className={styles.caption}>Профили уникализации появятся на этапе 5.</div>
      </Section>
    </div>
  );
}
