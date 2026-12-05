import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError } from "../api/client";
import type { Asset, AssetKind, JobEvent, TemplateRow } from "../api/types";
import { on } from "../api/ws";
import styles from "./Pages.module.css";
import lib from "./Library.module.css";

const KIND_LABEL: Record<AssetKind, string> = {
  video: "Фоновое видео",
  audio: "Музыка",
  image: "Картинка",
  font: "Шрифт",
};
const ACCEPT = ".mp4,.mov,.mkv,.webm,.m4v,.mp3,.wav,.m4a,.aac,.ogg,.flac,.opus,.png,.jpg,.jpeg,.webp,.ttf,.otf";

function size(bytes: number): string {
  return bytes > 1 << 20 ? `${(bytes / (1 << 20)).toFixed(1)} МБ` : `${Math.ceil(bytes / 1024)} КБ`;
}

function details(a: Asset): string {
  const parts: string[] = [];
  if (a.width && a.height) parts.push(`${a.width}×${a.height}`);
  if (a.duration_ms) parts.push(`${(a.duration_ms / 1000).toFixed(1)} с`);
  if (a.font_family) parts.push(a.font_family);
  parts.push(size(a.bytes));
  if (a.kind === "video") parts.push(a.normalized ? "готово" : "готовится…");
  return parts.join(" · ");
}

function errorText(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : String(e);
}

export default function Library() {
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [templates, setTemplates] = useState<TemplateRow[]>([]);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);
  const [uploading, setUploading] = useState(0);
  const input = useRef<HTMLInputElement>(null);

  const refresh = useCallback(() => {
    Promise.all([api.listAssets(), api.listTemplates()])
      .then(([a, t]) => {
        setAssets(a);
        setTemplates(t);
      })
      .catch((e: unknown) => setMessage({ text: errorText(e), error: true }));
  }, []);

  useEffect(() => {
    refresh();
    return on("job_done", (ev) => {
      if ((ev.payload as unknown as JobEvent).kind === "normalize_asset") refresh();
    });
  }, [refresh]);

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    setMessage(null);
    const errors: string[] = [];
    for (const file of Array.from(files)) {
      setUploading((n) => n + 1);
      try {
        const r = await api.uploadAsset(file);
        if (!r.created) errors.push(`${file.name}: уже есть в библиотеке`);
      } catch (e) {
        errors.push(`${file.name}: ${errorText(e)}`);
      } finally {
        setUploading((n) => n - 1);
      }
    }
    if (errors.length) setMessage({ text: errors.join("; "), error: true });
    if (input.current) input.current.value = "";
    refresh();
  }

  async function act(fn: () => Promise<unknown>) {
    setMessage(null);
    try {
      await fn();
    } catch (e) {
      setMessage({ text: errorText(e), error: true });
    }
    refresh();
  }

  return (
    <section>
      <h1>Библиотека</h1>
      {message && <p className={message.error ? styles.error : styles.ok}>{message.text}</p>}

      <h2>Ассеты</h2>
      <div className={styles.toolbar}>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          onChange={(e) => void upload(e.target.files)}
        />
        {uploading > 0 && <span className={styles.muted}>Загрузка…</span>}
        <span className={styles.muted}>
          Видео для фона, музыка, картинки баннеров, шрифты .ttf/.otf
        </span>
      </div>
      {assets === null ? (
        <p className={styles.muted}>Загрузка…</p>
      ) : assets.length === 0 ? (
        <p className={styles.muted}>Пока пусто.</p>
      ) : (
        <div className={lib.grid}>
          {assets.map((a) => (
            <div key={a.sha256} className={lib.card}>
              <img
                className={lib.thumb}
                src={api.thumbUrl(a.sha256) + (a.normalized ? "?n=1" : "")}
                alt=""
                loading="lazy"
              />
              <div className={lib.name} title={a.orig_name}>
                {a.orig_name}
              </div>
              <div className={styles.muted}>{KIND_LABEL[a.kind]}</div>
              <div className={lib.meta}>{details(a)}</div>
              <button
                className={styles.danger}
                onClick={() => {
                  if (window.confirm(`Удалить «${a.orig_name}»?`)) {
                    void act(() => api.deleteAsset(a.sha256));
                  }
                }}
              >
                Удалить
              </button>
            </div>
          ))}
        </div>
      )}

      <h2>Шаблоны</h2>
      <p className={styles.muted}>
        Новый шаблон сохраняется из редактора кнопкой «Сохранить как шаблон». Шаблон по умолчанию
        применяется к каждому новому клипу.
      </p>
      <table className={styles.table}>
        <thead>
          <tr>
            <th>Название</th>
            <th>Раскладка</th>
            <th>Ассеты</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {templates.map((t) => {
            const used = [t.body.background && "фон", t.body.music && "музыка",
              t.body.banner && "баннер", t.body.subtitles.style.font && "шрифт"].filter(Boolean);
            return (
              <tr key={t.id}>
                <td>
                  {t.name}
                  {t.origin === "builtin" && <span className={styles.muted}> (встроенный)</span>}
                  {t.is_default && <strong> · по умолчанию</strong>}
                </td>
                <td>
                  {t.body.layout.preset === "full"
                    ? "весь экран"
                    : `сплит ${Math.round(t.body.layout.main_height_ratio * 100)}%`}
                </td>
                <td className={styles.muted}>{used.join(", ") || "—"}</td>
                <td className={lib.actions}>
                  <button
                    className={styles.button}
                    disabled={t.is_default}
                    onClick={() => void act(() => api.updateTemplate(t.id, { make_default: true }))}
                  >
                    По умолчанию
                  </button>
                  {t.origin !== "builtin" && (
                    <>
                      <button
                        className={styles.button}
                        onClick={() => {
                          const name = window.prompt("Новое название", t.name)?.trim();
                          if (name) void act(() => api.updateTemplate(t.id, { name }));
                        }}
                      >
                        Переименовать
                      </button>
                      <button
                        className={styles.danger}
                        onClick={() => {
                          if (window.confirm(`Удалить шаблон «${t.name}»?`)) {
                            void act(() => api.deleteTemplate(t.id));
                          }
                        }}
                      >
                        Удалить
                      </button>
                    </>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
