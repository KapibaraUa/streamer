import { useEffect, useState } from "react";

import { api } from "../api/client";
import type { ExportRow, Job, JobEvent, JobKind } from "../api/types";
import { on } from "../api/ws";
import { useEditor } from "../store/editor";
import page from "../pages/Pages.module.css";
import styles from "./Editor.module.css";

interface Running {
  id: string;
  kind: JobKind;
  progress: number;
}

interface Props {
  clipId: string;
}

const LABEL: Partial<Record<JobKind, string>> = { preview: "Превью", export: "Экспорт" };

/** Кнопки «Превью» и «Экспорт», прогресс, готовое превью и «Показать файл». */
export default function RenderBar({ clipId }: Props) {
  const [running, setRunning] = useState<Running[]>([]);
  const [previewVersion, setPreviewVersion] = useState<number | null>(null);
  const [exports, setExports] = useState<ExportRow[]>([]);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);
  const saveNow = useEditor((s) => s.saveNow);

  useEffect(() => {
    let alive = true;
    api
      .clipExports(clipId)
      .then((rows) => alive && setExports(rows))
      .catch(() => undefined);
    api
      .listJobs(clipId, true)
      .then((jobs: Job[]) => {
        if (!alive) return;
        setRunning(
          jobs
            .filter((j) => j.kind === "preview" || j.kind === "export")
            .map((j) => ({ id: j.id, kind: j.kind, progress: j.progress })),
        );
      })
      .catch(() => undefined);
    const offProgress = on("job_progress", (ev) => {
      const p = ev.payload as unknown as JobEvent;
      if (p.clip_id !== clipId) return;
      setRunning((rs) =>
        rs.map((r) => (r.id === p.job_id ? { ...r, progress: p.progress ?? r.progress } : r)),
      );
    });
    const offDone = on("job_done", (ev) => {
      const p = ev.payload as unknown as JobEvent;
      if (p.clip_id !== clipId || (p.kind !== "preview" && p.kind !== "export")) return;
      setRunning((rs) => rs.filter((r) => r.id !== p.job_id));
      const warnings = p.result?.warnings?.length ? ` (${p.result.warnings.join("; ")})` : "";
      if (p.status === "done" && p.kind === "preview") {
        setPreviewVersion(p.result?.version ?? Date.now());
        setMessage(warnings ? { text: `Превью готово${warnings}`, error: false } : null);
      } else if (p.status === "done" && p.kind === "export") {
        setMessage({ text: `Экспорт готов: ${p.result?.path ?? ""}${warnings}`, error: false });
        void api.clipExports(clipId).then(setExports);
      } else if (p.status === "failed") {
        setMessage({ text: `${LABEL[p.kind]}: ошибка — ${p.error ?? ""}`, error: true });
      }
    });
    return () => {
      alive = false;
      offProgress();
      offDone();
    };
  }, [clipId]);

  async function start(kind: "preview" | "export") {
    setMessage(null);
    try {
      await saveNow(); // рендерится сохранённый проект
      if (useEditor.getState().dirty) throw new Error("Проект не сохранён");
      const { job_id } = await api.render(clipId, kind);
      setRunning((rs) => [
        ...rs.filter((r) => !(kind === "preview" && r.kind === "preview")),
        { id: job_id, kind, progress: 0 },
      ]);
    } catch (e) {
      setMessage({ text: e instanceof Error ? e.message : String(e), error: true });
    }
  }

  const busy = (kind: JobKind) => running.some((r) => r.kind === kind);
  const last = exports[0];

  return (
    <div className={styles.renderBar}>
      <div className={styles.row}>
        <button className={page.button} disabled={busy("preview")} onClick={() => start("preview")}>
          Превью
        </button>
        <button className={page.primary} disabled={busy("export")} onClick={() => start("export")}>
          Экспорт
        </button>
      </div>
      {running.map((r) => (
        <div key={r.id} className={styles.progress}>
          <span>{LABEL[r.kind]}</span>
          <progress max={1} value={r.progress} />
          <button className={page.button} onClick={() => void api.cancelJob(r.id)}>
            ✕
          </button>
        </div>
      ))}
      {message && (
        <div className={message.error ? styles.errorText : styles.caption}>{message.text}</div>
      )}
      {last && (
        <div className={styles.row}>
          <span className={styles.caption} title={last.path}>
            Последний экспорт: {new Date(last.created_at).toLocaleTimeString("ru-RU")}
          </span>
          <button className={page.button} onClick={() => void api.reveal(last.id)}>
            Показать файл
          </button>
        </div>
      )}
      {previewVersion !== null && (
        <video
          className={styles.preview}
          src={`${api.mediaUrl(clipId, "preview.mp4")}?v=${previewVersion}`}
          controls
          autoPlay
        />
      )}
    </div>
  );
}
