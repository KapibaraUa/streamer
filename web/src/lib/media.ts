// Проверка, умеет ли браузер декодировать видео клипа.

const MIME: Record<string, string> = {
  h264: 'video/mp4; codecs="avc1.64002A, mp4a.40.2"',
  hevc: 'video/mp4; codecs="hvc1.1.6.L120.90"',
  av1: 'video/mp4; codecs="av01.0.08M.08"',
};

/** Умеет ли браузер показать видео этого кодека без перекодирования. */
export function canPlay(codec: string | null): boolean {
  if (codec === "h264") return true;
  const mime = codec ? MIME[codec] : undefined;
  return mime !== undefined && document.createElement("video").canPlayType(mime) !== "";
}
