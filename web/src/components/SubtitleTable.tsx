import type { Cue } from "../api/types";
import { addCue, cueAt, mergeWithNext, removeCue, splitCue, updateCue } from "../lib/cues";
import { formatMs } from "../lib/timemap";
import page from "../pages/Pages.module.css";
import styles from "./Editor.module.css";

interface Props {
  cues: Cue[];
  durationMs: number;
  positionMs: number;
  onChange: (cues: Cue[]) => void;
  onSeek: (ms: number) => void;
}

const toSec = (ms: number) => (ms / 1000).toFixed(2);
const fromSec = (v: string) => Math.round(Number(v) * 1000);

/** Реплики субтитров: время, текст, разбиение и слияние. */
export default function SubtitleTable({ cues, durationMs, positionMs, onChange, onSeek }: Props) {
  const current = cueAt(cues, positionMs);

  return (
    <div className={styles.subs}>
      <div className={styles.row}>
        <strong>Субтитры</strong>
        <span className={styles.caption}>{cues.length} реплик</span>
        <button className={page.button} onClick={() => onChange(addCue(cues, positionMs, durationMs))}>
          + Реплика здесь
        </button>
        <button
          className={page.button}
          disabled={current < 0}
          onClick={() => onChange(splitCue(cues, current, positionMs))}
        >
          Разбить здесь
        </button>
      </div>
      {cues.length === 0 && (
        <div className={styles.caption}>
          Реплик нет. Добавьте вручную; автоматическая расшифровка появится на этапе 4.
        </div>
      )}
      <table className={styles.subsTable}>
        <tbody>
          {cues.map((c, i) => (
            <tr key={i} className={i === current ? styles.activeRow : undefined}>
              <td>
                <button className={page.button} title="Перейти" onClick={() => onSeek(c.start_ms)}>
                  {formatMs(c.start_ms)}
                </button>
              </td>
              <td>
                <input
                  type="number"
                  step={0.1}
                  min={0}
                  aria-label="Начало, с"
                  value={toSec(c.start_ms)}
                  onChange={(e) => onChange(updateCue(cues, i, { start_ms: fromSec(e.target.value) }))}
                />
              </td>
              <td>
                <input
                  type="number"
                  step={0.1}
                  min={0}
                  aria-label="Конец, с"
                  value={toSec(c.end_ms)}
                  onChange={(e) => onChange(updateCue(cues, i, { end_ms: fromSec(e.target.value) }))}
                />
              </td>
              <td className={styles.subsText}>
                <input
                  type="text"
                  value={c.text}
                  maxLength={200}
                  placeholder="Текст реплики"
                  onChange={(e) => onChange(updateCue(cues, i, { text: e.target.value }))}
                />
              </td>
              <td>
                <button
                  className={page.button}
                  title="Слить со следующей"
                  disabled={i === cues.length - 1}
                  onClick={() => onChange(mergeWithNext(cues, i))}
                >
                  ⤵
                </button>
                <button
                  className={page.danger}
                  title="Удалить"
                  onClick={() => onChange(removeCue(cues, i))}
                >
                  ✕
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
