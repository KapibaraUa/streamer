import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api/client";
import type { Asset, Clip, JobEvent, TemplateRow, TimeMapData, Waveform } from "../api/types";
import { on } from "../api/ws";
import Player, { type PlayerHandle } from "../components/Player";
import RenderBar from "../components/RenderBar";
import SnapshotView from "../components/SnapshotView";
import SubtitleTable from "../components/SubtitleTable";
import TemplatePanel from "../components/TemplatePanel";
import Timeline from "../components/Timeline";
import ui from "../components/Editor.module.css";
import { canPlay } from "../lib/media";
import { clipToStream, durationMs, formatClock, formatMs } from "../lib/timemap";
import { useEditor } from "../store/editor";
import styles from "./Pages.module.css";

const MIN_LEN_MS = 1000;

type ProxyState = { clipId: string; state: "working" | "ready" | "failed"; error?: string };

/** Прокси для кодека, который браузер не декодирует: готовый, в работе или новый. */
async function ensureProxy(clipId: string): Promise<ProxyState> {
  const head = await fetch(api.mediaUrl(clipId, "proxy.mp4"), { headers: { Range: "bytes=0-0" } });
  if (head.ok) return { clipId, state: "ready" };
  const active = await api.listJobs(clipId, true);
  if (!active.some((j) => j.kind === "proxy")) await api.render(clipId, "proxy");
  return { clipId, state: "working" };
}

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
  const [assets, setAssets] = useState<Asset[]>([]);
  const [templates, setTemplates] = useState<TemplateRow[]>([]);
  const [proxy, setProxy] = useState<ProxyState | null>(null);
  const [libraryVersion, setLibraryVersion] = useState(0);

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
    let alive = true;
    Promise.all([api.listAssets(), api.listTemplates()])
      .then(([a, t]) => {
        if (!alive) return;
        setAssets(a);
        setTemplates(t);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [libraryVersion]);

  const codec = editor.clip?.id === clipId ? editor.clip.codec : null;
  const needsProxy = editor.clip?.id === clipId && !canPlay(codec);
  useEffect(() => {
    if (!needsProxy) return;
    let alive = true;
    ensureProxy(clipId)
      .then((s) => alive && setProxy(s))
      .catch((e: unknown) => alive && setProxy({ clipId, state: "failed", error: String(e) }));
    const off = on("job_done", (ev) => {
      const p = ev.payload as unknown as JobEvent;
      if (p.clip_id !== clipId || p.kind !== "proxy") return;
      setProxy(
        p.status === "done"
          ? { clipId, state: "ready" }
          : { clipId, state: "failed", error: p.error ?? p.status },
      );
    });
    return () => {
      alive = false;
      off();
    };
  }, [clipId, needsProxy]);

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

  const proxyState = proxy?.clipId === clip.id ? proxy : null;
  const playerSrc = !needsProxy
    ? api.mediaUrl(clip.id)
    : proxyState?.state === "ready"
      ? api.mediaUrl(clip.id, "proxy.mp4")
      : null;
  const playerNote =
    proxyState?.state === "failed"
      ? `Не удалось сделать копию для просмотра: ${proxyState.error ?? ""}`
      : `Браузер не показывает видео ${clip.codec ?? "этого кодека"} — готовится копия для просмотра…`;
  const seek = (ms: number) => {
    setPosition(ms);
    player.current?.seek(ms);
  };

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
            src={playerSrc}
            placeholder={playerNote}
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
            onSeek={seek}
            onRange={setRange}
          />
          <SubtitleTable
            cues={project.subtitles.cues}
            durationMs={total}
            positionMs={position}
            onSeek={seek}
            onChange={(cues) =>
              editor.edit((p) => ({ ...p, subtitles: { ...p.subtitles, cues } }))
            }
          />
        </div>

        <aside className={ui.side}>
          <SnapshotView clipId={clip.id} project={project} positionMs={position} />
          <RenderBar clipId={clip.id} />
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
          <TemplatePanel
            clip={clip}
            project={project}
            assets={assets}
            templates={templates}
            edit={editor.edit}
            onTemplatesChanged={() => setLibraryVersion((v) => v + 1)}
          />
        </aside>
      </div>
    </section>
  );
}
