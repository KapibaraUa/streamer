import { forwardRef, useImperativeHandle, useRef } from "react";

import styles from "./Editor.module.css";

export interface PlayerHandle {
  seek: (ms: number) => void;
}

interface Props {
  src: string | null;
  /** Что показать вместо видео, пока его нет (например, готовится прокси). */
  placeholder?: string;
  inMs: number;
  outMs: number;
  onTime: (ms: number) => void;
}

/** Плеер `source.mp4` (или `proxy.mp4`); воспроизведение в пределах in/out. */
const Player = forwardRef<PlayerHandle, Props>(function Player(
  { src, placeholder, inMs, outMs, onTime },
  ref,
) {
  const video = useRef<HTMLVideoElement>(null);
  useImperativeHandle(ref, () => ({
    seek: (ms) => {
      if (video.current) video.current.currentTime = ms / 1000;
    },
  }));

  if (!src) return <div className={styles.unsupported}>{placeholder ?? "Видео недоступно"}</div>;

  return (
    <video
      ref={video}
      className={styles.video}
      src={src}
      controls
      preload="auto"
      onLoadedMetadata={(e) => {
        e.currentTarget.currentTime = inMs / 1000;
      }}
      onTimeUpdate={(e) => {
        const v = e.currentTarget;
        const ms = Math.round(v.currentTime * 1000);
        if (!v.paused && ms >= outMs) {
          v.pause();
          v.currentTime = outMs / 1000;
        }
        onTime(ms);
      }}
      onPlay={(e) => {
        const v = e.currentTarget;
        const ms = v.currentTime * 1000;
        if (ms < inMs - 50 || ms >= outMs - 50) v.currentTime = inMs / 1000;
      }}
    />
  );
});

export default Player;
