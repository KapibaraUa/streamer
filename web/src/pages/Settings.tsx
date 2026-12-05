import { useEffect, useState } from "react";

import { api, ApiError } from "../api/client";
import type { Encoders, Settings as SettingsT } from "../api/types";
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

const ENCODER_LABEL: Record<string, string> = {
  h264_nvenc: "NVIDIA (NVENC)",
  h264_amf: "AMD (AMF)",
  h264_qsv: "Intel (Quick Sync)",
  libx264: "Процессор (x264)",
};

/** Кодировщик и папка экспорта; результаты проверки кодировщиков. */
function RenderSettings({ saved, onSaved }: { saved: SettingsT; onSaved: (s: SettingsT) => void }) {
  const [enc, setEnc] = useState<Encoders | null>(null);
  const [probing, setProbing] = useState(false);
  const [dir, setDir] = useState(saved.exports_dir ?? "");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .encoders()
      .then(setEnc)
      .catch((e: unknown) => setError(String(e)));
  }, []);

  async function patch(p: Partial<SettingsT>) {
    try {
      onSaved(await api.putSettings(p));
      setEnc(await api.encoders());
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  }

  async function probe() {
    setProbing(true);
    try {
      setEnc(await api.probeEncoders());
    } catch (e) {
      setError(String(e));
    } finally {
      setProbing(false);
    }
  }

  return (
    <fieldset className={styles.group}>
      <legend>Рендер</legend>
      <label className={styles.rowWide}>
        <span>Кодировщик</span>
        <select
          value={saved.encoder ?? ""}
          onChange={(e) => void patch({ encoder: e.target.value || null })}
          className={styles.wide}
        >
          <option value="">Автоматически{enc?.best ? ` (${ENCODER_LABEL[enc.best]})` : ""}</option>
          {Object.entries(ENCODER_LABEL).map(([name, label]) => {
            const r = enc?.results.find((x) => x.name === name);
            return (
              <option key={name} value={name} disabled={r ? !r.ok : false}>
                {label}
                {r && !r.ok ? " — не работает" : ""}
              </option>
            );
          })}
        </select>
      </label>
      <div className={styles.encoders}>
        {enc?.results.length ? (
          enc.results.map((r) => (
            <div key={r.name} title={r.error ?? ""}>
              <span className={r.ok ? styles.ok : styles.error}>{r.ok ? "✓" : "✕"}</span>{" "}
              {ENCODER_LABEL[r.name] ?? r.name}
              {r.ok ? ` · ${r.seconds} с` : r.error ? ` · ${r.error}` : ""}
            </div>
          ))
        ) : (
          <div className={styles.unit}>Кодировщики ещё не проверялись.</div>
        )}
        <div>
          Сейчас используется: <strong>{enc ? (ENCODER_LABEL[enc.active] ?? enc.active) : "…"}</strong>
          {enc?.checked_at && (
            <span className={styles.unit}>
              {" "}· проверено {new Date(enc.checked_at).toLocaleString("ru-RU")}
            </span>
          )}
        </div>
        <button disabled={probing} onClick={() => void probe()}>
          {probing ? "Проверка…" : "Проверить заново"}
        </button>
      </div>
      <label className={styles.rowWide}>
        <span>Папка экспорта</span>
        <input
          type="text"
          className={styles.wide}
          placeholder="по умолчанию: Видео\Streamer"
          value={dir}
          onChange={(e) => setDir(e.target.value)}
          onBlur={() => {
            const next = dir.trim() || null;
            if (next !== saved.exports_dir) void patch({ exports_dir: next });
          }}
        />
      </label>
      {error && <div className={styles.error}>{error}</div>}
    </fieldset>
  );
}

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
      <RenderSettings saved={saved} onSaved={setSaved} />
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
