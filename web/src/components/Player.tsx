import { forwardRef, useImperativeHandle, useRef } from "react";

import styles from "./Editor.module.css";

export interface PlayerHandle {
  seek: (ms: number) => void;
}

interface Props {
  src: string;
  codec: string | null;
  inMs: number;
  outMs: number;
  onTime: (ms: number) => void;
}

const MIME: Record<string, string> = {
  h264: 'video/mp4; codecs="avc1.64002A, mp4a.40.2"',
  hevc: 'video/mp4; codecs="hvc1.1.6.L120.90"',
  av1: 'video/mp4; codecs="av01.0.08M.08"',
};

/** Плеер `source.mp4`; воспроизведение в пределах in/out. */
const Player = forwardRef<PlayerHandle, Props>(function Player(
  { src, codec, inMs, outMs, onTime },
  ref,
) {
  const video = useRef<HTMLVideoElement>(null);
  useImperativeHandle(ref, () => ({
    seek: (ms) => {
      if (video.current) video.current.currentTime = ms / 1000;
    },
  }));

  const mime = codec ? MIME[codec] : undefined;
  const playable = codec === "h264" || (mime !== undefined && document.createElement("video").canPlayType(mime) !== "");
  if (!playable) {
    return (
      <div className={styles.unsupported}>
        Браузер не умеет показывать видео {codec ?? "неизвестного кодека"}. Перекодирование для
        просмотра появится на этапе 3.
      </div>
    );
  }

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
