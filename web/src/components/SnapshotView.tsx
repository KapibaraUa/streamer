import { useEffect, useRef, useState } from "react";

import { api, ApiError } from "../api/client";
import type { Project } from "../api/types";
import styles from "./Editor.module.css";

export const SNAPSHOT_DELAY_MS = 300;

interface Props {
  clipId: string;
  project: Project;
  positionMs: number;
}

/** JPEG композиции в текущей позиции: запрос через 300 мс после последней правки. */
export default function SnapshotView({ clipId, project, positionMs }: Props) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const urlRef = useRef<string | null>(null);

  const { in_ms: inMs, out_ms: outMs } = project.source;
  const t = Math.min(Math.max(positionMs, inMs), outMs - 1);

  useEffect(() => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      setBusy(true);
      api
        .snapshot(clipId, t, project, ctrl.signal)
        .then((blob) => {
          const next = URL.createObjectURL(blob);
          if (urlRef.current) URL.revokeObjectURL(urlRef.current);
          urlRef.current = next;
          setUrl(next);
          setError(null);
          setBusy(false);
        })
        .catch((e: unknown) => {
          if (ctrl.signal.aborted) return;
          if (e instanceof ApiError && e.code === "cancelled") return;
          setError(e instanceof Error ? e.message : String(e));
          setBusy(false);
        });
    }, SNAPSHOT_DELAY_MS);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [clipId, project, t]);

  useEffect(
    () => () => {
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    },
    [],
  );

  return (
    <div className={styles.snapshot}>
      <div className={styles.snapshotFrame}>
        {url ? <img src={url} alt="Кадр композиции" /> : <span>Снимок строится…</span>}
        {busy && url && <span className={styles.snapshotBusy}>обновляется…</span>}
      </div>
      <div className={error ? styles.errorText : styles.caption}>
        {error ?? "Снимок композиции, без уникализации"}
      </div>
    </div>
  );
}
