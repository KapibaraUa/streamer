import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api/client";
import type { Clip, ClipStatus } from "../api/types";
import { on } from "../api/ws";
import { formatMs } from "../lib/timemap";
import styles from "./Pages.module.css";

type Tab = "candidates" | "clips";

const TAB_STATUSES: Record<Tab, ClipStatus[]> = {
  candidates: ["candidate"],
  clips: ["opened", "exported"],
};

function reasonLabel(r: unknown): string {
  if (typeof r === "string") return r === "manual" ? "вручную" : r;
  if (r && typeof r === "object" && "kind" in r) return String((r as { kind: unknown }).kind);
  return JSON.stringify(r);
}

export default function Candidates() {
  const navigate = useNavigate();
  const [tab, setTab] = useState<Tab>("candidates");
  const [clips, setClips] = useState<Clip[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(() => {
    api
      .listClips(TAB_STATUSES[tab])
      .then(setClips)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [tab]);

  useEffect(() => {
    refresh();
    const offs = [on("candidate_created", refresh), on("clip_updated", refresh)];
    return () => offs.forEach((off) => off());
  }, [refresh]);

  async function open(c: Clip) {
    if (c.status === "candidate") await api.patchClip(c.id, "opened");
    navigate(`/editor/${c.id}`);
  }

  async function discard(c: Clip) {
    try {
      if (c.status === "candidate") {
        await api.patchClip(c.id, "discarded");
      } else {
        if (!confirm("Удалить клип вместе с файлами? Готовые экспорты останутся.")) return;
        await api.deleteClip(c.id);
      }
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <section>
      <h1>Кандидаты и клипы</h1>
      <div className={styles.tabs}>
        <button
          className={tab === "candidates" ? styles.tabActive : styles.tab}
          onClick={() => setTab("candidates")}
        >
          Кандидаты
        </button>
        <button
          className={tab === "clips" ? styles.tabActive : styles.tab}
          onClick={() => setTab("clips")}
        >
          Открытые клипы
        </button>
        {error && <span className={styles.error}>{error}</span>}
      </div>

      {clips === null ? (
        <p className={styles.muted}>Загрузка…</p>
      ) : clips.length === 0 ? (
        <p className={styles.muted}>
          {tab === "candidates"
            ? "Автоматических кандидатов пока нет (поиск моментов появится на этапе 5)."
            : "Клипов пока нет. Заберите момент на странице «Каналы»."}
        </p>
      ) : (
        <table className={styles.table}>
          <thead>
            <tr>
              <th>Канал</th>
              <th>Когда</th>
              <th>Длина</th>
              <th>Причины</th>
              <th>Видео</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {clips.map((c) => (
              <tr key={c.id}>
                <td>{c.channel_name}</td>
                <td>{new Date(c.window_start_ms).toLocaleString("ru-RU")}</td>
                <td>{formatMs(c.window_end_ms - c.window_start_ms)}</td>
                <td>
                  <span className={styles.reasons}>
                    {c.reasons.map((r, i) => (
                      <span key={i} className={styles.tag}>
                        {reasonLabel(r)}
                      </span>
                    ))}
                  </span>
                </td>
                <td className={styles.muted}>
                  {c.codec} {c.width}×{c.height}
                </td>
                <td>
                  <span className={styles.grab}>
                    <button className={styles.primary} onClick={() => void open(c)}>
                      Открыть
                    </button>
                    <button className={styles.danger} onClick={() => void discard(c)}>
                      {c.status === "candidate" ? "Отклонить" : "Удалить"}
                    </button>
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
