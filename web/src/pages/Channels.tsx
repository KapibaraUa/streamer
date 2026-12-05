import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Channel, ChannelState, ChannelStatus } from "../api/types";
import { on } from "../api/ws";
import { formatClock } from "../lib/timemap";
import styles from "./Pages.module.css";

const QUALITIES = ["1080p60", "1080p", "720p60", "720p", "480p", "best"];
const REFRESH_MS = 5000;

const STATE_LABEL: Record<ChannelState, string> = {
  offline: "офлайн",
  live: "идёт запись",
  reconnecting: "переподключение",
  blocked: "заблокирован",
  disabled: "выключен",
};

function stateText(st: ChannelStatus | null): string {
  if (!st) return "—";
  let text = STATE_LABEL[st.state];
  if (st.state === "blocked" && st.reason) text += `: ${st.reason}`;
  else if (st.state === "disabled" && st.reason) text += ` (${st.reason})`;
  if (st.retry_at && st.state === "blocked") text += `, повтор в ${formatClock(st.retry_at)}`;
  return text;
}

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export default function Channels() {
  const navigate = useNavigate();
  const [channels, setChannels] = useState<Channel[] | null>(null);
  const [url, setUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [grabSeconds, setGrabSeconds] = useState<Record<number, string>>({});
  const [grabbing, setGrabbing] = useState<number | null>(null);
  const [defaultGrab, setDefaultGrab] = useState(120);
  const [windowS, setWindowS] = useState(900);

  const refresh = useCallback(() => {
    api.listChannels().then(setChannels).catch((e: unknown) => setError(errorText(e)));
  }, []);

  useEffect(() => {
    refresh();
    api
      .getSettings()
      .then((s) => {
        setDefaultGrab(s.grab_seconds);
        setWindowS(s.buffer_window_min * 60);
      })
      .catch(() => undefined);
    const timer = setInterval(refresh, REFRESH_MS);
    const off = on("channel_status", (ev) => {
      const st = ev.payload as unknown as ChannelStatus;
      setChannels((list) =>
        list ? list.map((c) => (c.id === st.channel_id ? { ...c, status: st } : c)) : list,
      );
    });
    return () => {
      clearInterval(timer);
      off();
    };
  }, [refresh]);

  async function add() {
    setError(null);
    try {
      await api.addChannel({ url: url.trim() });
      setUrl("");
      refresh();
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function patch(c: Channel, p: Parameters<typeof api.patchChannel>[1]) {
    setError(null);
    try {
      const next = await api.patchChannel(c.id, p);
      setChannels((list) => list?.map((x) => (x.id === c.id ? next : x)) ?? null);
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function remove(c: Channel) {
    if (!confirm(`Удалить канал ${c.display_name}? Буфер канала будет удалён, клипы останутся.`)) {
      return;
    }
    try {
      await api.deleteChannel(c.id);
      refresh();
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function grab(c: Channel) {
    const seconds = Number(grabSeconds[c.id] ?? defaultGrab);
    setError(null);
    setGrabbing(c.id);
    try {
      const { clip_id } = await api.grab(c.id, seconds);
      navigate(`/editor/${clip_id}`);
    } catch (e) {
      const msg =
        e instanceof ApiError && e.code === "buffer_short"
          ? "В буфере пока меньше 10 секунд"
          : e instanceof ApiError && e.code === "disk_limit"
            ? "Достигнут лимит диска — освободите место в «Кандидатах»"
            : errorText(e);
      setError(`${c.display_name}: ${msg}`);
    } finally {
      setGrabbing(null);
    }
  }

  return (
    <section>
      <h1>Каналы</h1>
      <form
        className={styles.toolbar}
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <input
          type="text"
          placeholder="twitch.tv/канал или kick.com/канал"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        <button className={styles.primary} disabled={!url.trim()} type="submit">
          Добавить
        </button>
        {error && <span className={styles.error}>{error}</span>}
      </form>

      {channels === null ? (
        <p className={styles.muted}>Загрузка…</p>
      ) : channels.length === 0 ? (
        <p className={styles.muted}>Каналов пока нет. Вставьте ссылку на канал Twitch или Kick.</p>
      ) : (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>Канал</th>
              <th>Состояние</th>
              <th>В буфере</th>
              <th>Качество</th>
              <th>Вкл.</th>
              <th>Захват</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {channels.map((c) => {
              const st = c.status;
              const canGrab = st?.state === "live" || st?.state === "reconnecting";
              return (
                <tr key={c.id}>
                  <td>
                    <a href={c.url} target="_blank" rel="noreferrer">
                      {c.display_name}
                    </a>{" "}
                    <span className={styles.muted}>{c.platform}</span>
                  </td>
                  <td>
                    <span className={`${styles.state} ${st ? styles[st.state] : ""}`}>
                      <span className={styles.dot} />
                      {stateText(st)}
                    </span>
                  </td>
                  <td>{Math.round(c.buffered_ms / 1000)} с</td>
                  <td>
                    <select
                      value={c.quality_prefs[0] ?? "best"}
                      onChange={(e) => {
                        const first = e.target.value;
                        const rest = c.quality_prefs.filter((q) => q !== first);
                        void patch(c, { quality_prefs: [first, ...rest] });
                      }}
                    >
                      {QUALITIES.map((q) => (
                        <option key={q} value={q}>
                          {q}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <input
                      type="checkbox"
                      checked={c.enabled}
                      onChange={(e) => void patch(c, { enabled: e.target.checked })}
                    />
                  </td>
                  <td>
                    <span className={styles.grab}>
                      <input
                        type="number"
                        min={10}
                        max={windowS}
                        value={grabSeconds[c.id] ?? String(defaultGrab)}
                        onChange={(e) => setGrabSeconds({ ...grabSeconds, [c.id]: e.target.value })}
                      />
                      <button
                        className={styles.primary}
                        disabled={!canGrab || grabbing !== null}
                        onClick={() => void grab(c)}
                      >
                        {grabbing === c.id ? "Забираю…" : "Забрать"}
                      </button>
                    </span>
                  </td>
                  <td>
                    <button className={styles.danger} onClick={() => void remove(c)}>
                      Удалить
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}
