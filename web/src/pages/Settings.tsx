import { useEffect, useState } from "react";

import { api, ApiError } from "../api/client";
import type { Settings as SettingsT } from "../api/types";
import styles from "./Settings.module.css";

type NumericKey = {
  [K in keyof SettingsT]: SettingsT[K] extends number ? K : never;
}[keyof SettingsT];

interface Field {
  key: NumericKey;
  label: string;
  unit?: string;
  step?: number;
}

const GROUPS: { title: string; fields: Field[] }[] = [
  {
    title: "Буфер и диск",
    fields: [
      { key: "buffer_window_min", label: "Окно буфера", unit: "мин" },
      { key: "grab_seconds", label: "Ручной захват по умолчанию", unit: "с" },
      { key: "disk_limit_gb", label: "Лимит диска", unit: "ГБ", step: 1 },
      { key: "candidate_ttl_h", label: "Хранить неоткрытых кандидатов", unit: "ч" },
    ],
  },
  {
    title: "Детектор: чат",
    fields: [
      { key: "chat_k", label: "Во сколько раз выше обычного", step: 0.1 },
      { key: "chat_min_messages", label: "Минимум сообщений за корзину" },
      { key: "chat_window_before_s", label: "Окно до сообщения", unit: "с" },
      { key: "chat_window_after_s", label: "Окно после сообщения", unit: "с" },
    ],
  },
  {
    title: "Детектор: звук",
    fields: [
      { key: "loud_db", label: "Порог громкости", unit: "дБ", step: 0.5 },
      { key: "vad_threshold", label: "Порог речи VAD", step: 0.05 },
    ],
  },
  {
    title: "Распознавание речи",
    fields: [
      { key: "stt_daily_audio_min", label: "Дневной лимит аудио", unit: "мин" },
      { key: "stt_daily_requests", label: "Дневной лимит запросов" },
    ],
  },
];

export default function Settings() {
  const [saved, setSaved] = useState<SettingsT | null>(null);
  const [draft, setDraft] = useState<Partial<Record<NumericKey, string>>>({});
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  useEffect(() => {
    api
      .getSettings()
      .then(setSaved)
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (error && !saved) return <p className={styles.error}>{error}</p>;
  if (!saved) return <p>Загрузка…</p>;

  const changed = Object.keys(draft).length > 0;

  async function save() {
    const patch: Partial<SettingsT> = {};
    for (const [k, v] of Object.entries(draft)) {
      (patch as Record<string, number>)[k] = Number(v);
    }
    try {
      const next = await api.putSettings(patch);
      setSaved(next);
      setDraft({});
      setError(null);
      setStatus("Сохранено");
    } catch (e) {
      setStatus(null);
      setError(e instanceof ApiError ? e.message : String(e));
    }
  }

  return (
    <section>
      <h1>Настройки</h1>
      {GROUPS.map((group) => (
        <fieldset key={group.title} className={styles.group}>
          <legend>{group.title}</legend>
          {group.fields.map((f) => (
            <label key={f.key} className={styles.row}>
              <span>{f.label}</span>
              <input
                type="number"
                step={f.step ?? 1}
                value={draft[f.key] ?? String(saved[f.key])}
                onChange={(e) => {
                  setStatus(null);
                  setDraft({ ...draft, [f.key]: e.target.value });
                }}
              />
              <span className={styles.unit}>{f.unit ?? ""}</span>
            </label>
          ))}
        </fieldset>
      ))}
      <div className={styles.actions}>
        <button disabled={!changed} onClick={save}>
          Сохранить
        </button>
        <button disabled={!changed} onClick={() => setDraft({})}>
          Отменить
        </button>
        {status && <span className={styles.ok}>{status}</span>}
        {error && <span className={styles.error}>{error}</span>}
      </div>
    </section>
  );
}
