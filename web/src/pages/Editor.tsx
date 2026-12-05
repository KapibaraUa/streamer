import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api/client";
import type { Clip, TimeMapData, Waveform } from "../api/types";
import { on } from "../api/ws";
import Player, { type PlayerHandle } from "../components/Player";
import Timeline from "../components/Timeline";
import ui from "../components/Editor.module.css";
import { clipToStream, durationMs, formatClock, formatMs } from "../lib/timemap";
import { useEditor } from "../store/editor";
import styles from "./Pages.module.css";

const MIN_LEN_MS = 1000;

export default function Editor() {
  const { clipId = "" } = useParams();
  const editor = useEditor();
  const player = useRef<PlayerHandle>(null);
  const [loaded, setLoaded] = useState<{
    clipId: string;
    waveform: Waveform;
    timemap: TimeMapData;
  } | null>(null);
  const media = loaded?.clipId === clipId ? loaded : null;
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [position, setPosition] = useState(0);

  const { load, saveNow, onClipUpdated, reset } = editor;

  useEffect(() => {
    void load(clipId);
    Promise.all([api.waveform(clipId), api.timemap(clipId)])
      .then(([waveform, timemap]) => setLoaded({ clipId, waveform, timemap }))
      .catch((e: unknown) => setMediaError(e instanceof Error ? e.message : String(e)));
    const off = on("clip_updated", (ev) => {
      const clip = (ev.payload as { clip?: Clip }).clip;
      if (clip) onClipUpdated(clip);
    });
    return () => {
      off();
      void saveNow().finally(reset);
    };
  }, [clipId, load, saveNow, onClipUpdated, reset]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (!(e.ctrlKey || e.metaKey) || e.target instanceof HTMLInputElement) return;
      const key = e.key.toLowerCase();
      if (key === "z" && !e.shiftKey) {
        e.preventDefault();
        useEditor.getState().undo();
      } else if (key === "y" || (key === "z" && e.shiftKey)) {
        e.preventDefault();
        useEditor.getState().redo();
      } else if (key === "s") {
        e.preventDefault();
        void useEditor.getState().saveNow();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const { clip, project } = editor;
  if (editor.error && !project) return <p className={styles.error}>{editor.error}</p>;
  if (mediaError) return <p className={styles.error}>{mediaError}</p>;
  if (!clip || !project || !media) return <p className={styles.muted}>Загрузка…</p>;

  const total = durationMs(media.timemap);
  const { in_ms: inMs, out_ms: outMs } = project.source;

  function setRange(nextIn: number, nextOut: number) {
    const a = Math.max(0, Math.min(nextIn, total - MIN_LEN_MS));
    const b = Math.min(total, Math.max(nextOut, a + MIN_LEN_MS));
    editor.edit((p) =>
      p.source.in_ms === a && p.source.out_ms === b
        ? p
        : { ...p, source: { ...p.source, in_ms: a, out_ms: b } },
    );
  }

  const saveState = editor.saving
    ? "сохранение…"
    : editor.dirty
      ? "есть несохранённые правки"
      : "сохранено";

  return (
    <section>
      <div className={ui.header}>
        <h1>{clip.channel_name}</h1>
        <span className={styles.muted}>
          {new Date(clip.window_start_ms).toLocaleString("ru-RU")} · {clip.width}×{clip.height}{" "}
          {clip.codec}
        </span>
        <Link to="/candidates" className={styles.muted}>
          ← к списку
        </Link>
      </div>

      {editor.notice && (
        <div className={ui.notice}>
          <span>{editor.notice}</span>
          <button className={styles.button} onClick={editor.dismissNotice}>
            Понятно
          </button>
        </div>
      )}

      <div className={ui.layout}>
        <div>
          <Player
            ref={player}
            src={api.mediaUrl(clip.id)}
            codec={clip.codec}
            inMs={inMs}
            outMs={outMs}
            onTime={setPosition}
          />
          <Timeline
            waveform={media.waveform}
            timemap={media.timemap}
            durationMs={total}
            inMs={inMs}
            outMs={outMs}
            positionMs={position}
            onSeek={(ms) => {
              setPosition(ms);
              player.current?.seek(ms);
            }}
            onRange={setRange}
          />
        </div>

        <aside className={ui.side}>
          <div className={ui.row}>
            <span className={ui.label}>Начало</span>
            <span>{formatMs(inMs)}</span>
          </div>
          <div className={ui.row}>
            <span className={ui.label}>Конец</span>
            <span>{formatMs(outMs)}</span>
          </div>
          <div className={ui.row}>
            <span className={ui.label}>Длина</span>
            <span>{formatMs(outMs - inMs)}</span>
          </div>
          <div className={ui.row}>
            <button className={styles.button} onClick={() => setRange(position, outMs)}>
              Начало здесь
            </button>
            <button className={styles.button} onClick={() => setRange(inMs, position)}>
              Конец здесь
            </button>
          </div>
          <div className={ui.row}>
            <span className={ui.label}>Позиция</span>
            <span>{formatMs(position)}</span>
          </div>
          <div className={ui.row}>
            <span className={ui.label}>Время эфира</span>
            <span>
              {formatClock(clipToStream(media.timemap, position))}
              {media.timemap.time_approx ? " (прибл.)" : ""}
            </span>
          </div>
          {media.timemap.gaps.length > 0 && (
            <div className={styles.muted}>
              Пропусков в клипе: {media.timemap.gaps.length} (отмечены на волне)
            </div>
          )}
          <div className={ui.row}>
            <button
              className={styles.button}
              disabled={editor.past.length === 0}
              onClick={editor.undo}
            >
              Отменить
            </button>
            <button
              className={styles.button}
              disabled={editor.future.length === 0}
              onClick={editor.redo}
            >
              Повторить
            </button>
          </div>
          <div className={editor.error ? styles.error : styles.muted}>
            {editor.error ?? saveState}
          </div>
          <div className={styles.muted}>
            Шаблоны, субтитры, превью и экспорт появятся на этапах 3–4.
          </div>
        </aside>
      </div>
    </section>
  );
}
