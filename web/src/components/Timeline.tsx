import { useEffect, useRef } from "react";
import WaveSurfer from "wavesurfer.js";
import RegionsPlugin, { type Region } from "wavesurfer.js/plugins/regions";

import type { TimeMapData, Waveform } from "../api/types";
import styles from "./Editor.module.css";

const GAP_LABEL = { ad: "реклама", lost: "потеря", reconnect: "переподключение" } as const;

interface Props {
  waveform: Waveform;
  timemap: TimeMapData;
  durationMs: number;
  inMs: number;
  outMs: number;
  positionMs: number;
  onSeek: (ms: number) => void;
  onRange: (inMs: number, outMs: number) => void;
}

/** Волна клипа, регион in/out с перетаскиванием, метки пропусков. */
export default function Timeline(props: Props) {
  const { waveform, timemap, durationMs, inMs, outMs, positionMs, onSeek, onRange } = props;
  const container = useRef<HTMLDivElement>(null);
  const ws = useRef<WaveSurfer | null>(null);
  const region = useRef<Region | null>(null);
  const handlers = useRef({ onSeek, onRange });
  useEffect(() => {
    handlers.current = { onSeek, onRange };
  }, [onSeek, onRange]);

  useEffect(() => {
    if (!container.current) return;
    const regions = RegionsPlugin.create();
    const peaks = waveform.peaks.map((v) => v / 255);
    const instance = WaveSurfer.create({
      container: container.current,
      height: 96,
      waveColor: "#4f8cff",
      progressColor: "#2c5ab8",
      cursorColor: "#ffffff",
      peaks: [peaks],
      duration: durationMs / 1000,
      interact: true,
      plugins: [regions],
    });
    ws.current = instance;
    instance.on("interaction", (t) => handlers.current.onSeek(Math.round(t * 1000)));
    instance.on("decode", () => {
      region.current = regions.addRegion({
        start: inMs / 1000,
        end: outMs / 1000,
        color: "rgba(79, 140, 255, 0.18)",
        drag: true,
        resize: true,
        minLength: 1,
      });
      for (const g of timemap.gaps) {
        regions.addRegion({
          start: g.clip_ms / 1000,
          content: GAP_LABEL[g.reason],
          color: "#f0b429",
          drag: false,
          resize: false,
        });
      }
    });
    regions.on("region-updated", (r) => {
      if (r !== region.current) return;
      handlers.current.onRange(Math.round(r.start * 1000), Math.round(r.end * 1000));
    });
    return () => {
      instance.destroy();
      ws.current = null;
      region.current = null;
    };
    // Волна пересоздаётся только для другого клипа; in/out синхронизируются ниже.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [waveform, timemap, durationMs]);

  useEffect(() => {
    const r = region.current;
    if (r && (Math.abs(r.start * 1000 - inMs) > 1 || Math.abs(r.end * 1000 - outMs) > 1)) {
      r.setOptions({ start: inMs / 1000, end: outMs / 1000 });
    }
  }, [inMs, outMs]);

  useEffect(() => {
    ws.current?.setTime(positionMs / 1000);
  }, [positionMs]);

  return <div ref={container} className={styles.timeline} />;
}
