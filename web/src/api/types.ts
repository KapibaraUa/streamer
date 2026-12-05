// Типы повторяют `src/streamer/web/dto.py` и `src/streamer/config.py`.

export type ErrorCode =
  | "not_found"
  | "channel_offline"
  | "buffer_short"
  | "stale"
  | "cancelled"
  | "validation"
  | "disk_limit"
  | "bad_url"
  | "unauthorized"
  | "bad_host"
  | "bad_origin"
  | "internal"
  | "exists"
  | "in_use"
  | "unsupported"
  | "bad_media"
  | "bad_font"
  | "missing_asset"
  | "invalid"
  | "too_large"
  | "empty"
  | "render_failed"
  | "timeout";

export interface ErrorBody {
  error: ErrorCode | string;
  message: string;
}

export interface Settings {
  port: number;
  buffer_window_min: number;
  disk_limit_gb: number;
  candidate_ttl_h: number;
  grab_seconds: number;
  live_poll_s: number;
  chat_bucket_s: number;
  chat_baseline_min: number;
  chat_k: number;
  chat_min_messages: number;
  reaction_words: string[];
  reaction_weight: number;
  chat_window_before_s: number;
  chat_window_after_s: number;
  audio_window_before_s: number;
  audio_window_after_s: number;
  loud_db: number;
  loud_min_s: number;
  vad_threshold: number;
  vad_share: number;
  merge_gap_s: number;
  cooldown_s: number;
  candidate_max_s: number;
  kick_chat_enabled: boolean;
  kick_realtime_api: string;
  stt_base_url: string;
  stt_model: string;
  stt_daily_audio_min: number;
  stt_daily_requests: number;
  exports_dir: string | null;
  encoder: string | null;
}

export type EventType =
  | "channel_status"
  | "candidate_created"
  | "clip_updated"
  | "job_progress"
  | "job_done"
  | "disk_warning";

export interface ServerEvent {
  type: EventType;
  payload: Record<string, unknown>;
}

export interface Health {
  version: string;
  dev: boolean;
}

// --- каналы ---

export type Platform = "twitch" | "kick";
export type ChannelState = "offline" | "live" | "reconnecting" | "blocked" | "disabled";

export interface ChannelStatus {
  channel_id: number;
  state: ChannelState;
  reason: string | null;
  since: number;
  session_id: number | null;
  quality: string | null;
  retry_at: number | null;
}

export interface Channel {
  id: number;
  platform: Platform;
  slug: string;
  url: string;
  display_name: string;
  quality_prefs: string[];
  language: string | null;
  chat_enabled: boolean;
  kick_chatroom_id: number | null;
  enabled: boolean;
  created_at: number;
  status: ChannelStatus | null;
  buffered_ms: number;
}

export interface ChannelIn {
  url: string;
  quality_prefs?: string[];
  language?: string;
}

export type ChannelPatch = Partial<
  Pick<Channel, "display_name" | "quality_prefs" | "language" | "chat_enabled" | "enabled">
>;

// --- клипы ---

export type ClipStatus = "candidate" | "opened" | "exported" | "discarded";

export interface Clip {
  id: string;
  channel_id: number | null;
  channel_name: string;
  kind: "manual" | "auto";
  status: ClipStatus;
  window_start_ms: number;
  window_end_ms: number;
  reasons: unknown[];
  codec: string | null;
  width: number | null;
  height: number | null;
  sample_rate: number | null;
  bytes: number;
  needs_proxy: boolean;
  subs_edited: boolean;
  revision: number;
  stt_status: string;
  created_at: number;
  expires_at: number | null;
}

export interface Waveform {
  step_ms: number;
  peaks: number[];
}

export type GapReason = "ad" | "lost" | "reconnect";

export interface TimeMapPiece {
  clip_ms: number;
  stream_ms: number;
  duration_ms: number;
}

export interface Gap {
  clip_ms: number;
  stream_ms_from: number;
  stream_ms_to: number;
  reason: GapReason;
}

export interface TimeMapData {
  pieces: TimeMapPiece[];
  gaps: Gap[];
  time_approx: boolean;
}

// --- проект (edl/schema.py) ---

export interface Crop {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Cue {
  start_ms: number;
  end_ms: number;
  text: string;
}

export interface SubtitleStyle {
  font: string | null;
  size_px: number;
  primary: string;
  outline: string;
  outline_px: number;
  margin_v_px: number;
  max_chars_per_line: number;
  uppercase: boolean;
}

export interface Project {
  edl_version: number;
  canvas: { w: 1080; h: 1920; fps: 30 | 60 };
  source: { clip_id: string; in_ms: number; out_ms: number; crop: Crop };
  layout: { preset: "full" | "split_top_bottom" | "split_bottom_top"; main_height_ratio: number };
  background: { asset: string; start_ms: number; mode: "loop" } | null;
  music: { asset: string; start_ms: number; gain_db: number; duck_under_speech: boolean } | null;
  banner: {
    asset: string;
    x: number;
    y: number;
    w: number;
    from_ms: number;
    to_ms: number | null;
  } | null;
  subtitles: { style: SubtitleStyle; cues: Cue[] };
  filters: { sharpen: number; saturation: number; contrast: number; brightness: number };
  uniq: { profile: "off" | "light" | "medium" | "strong"; seed: number | null };
}

export interface ProjectEnvelope {
  revision: number;
  project: Project;
}

// --- задачи и экспорт ---

export type JobKind = "preview" | "proxy" | "export" | "stt" | "normalize_asset";
export type JobStatus = "queued" | "running" | "done" | "failed" | "cancelled";

export interface JobResult {
  media?: string;
  version?: number;
  export_id?: number;
  path?: string;
  encoder?: string;
  warnings?: string[];
  sha256?: string;
}

export interface Job {
  id: string;
  kind: JobKind;
  clip_id: string | null;
  status: JobStatus;
  progress: number;
  error: string | null;
  result: JobResult | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
}

/** Полезная нагрузка событий `job_progress` и `job_done`. */
export interface JobEvent {
  job_id: string;
  kind: JobKind;
  clip_id: string | null;
  progress?: number;
  status?: JobStatus;
  error?: string | null;
  result?: JobResult | null;
}

export interface ExportRow {
  id: number;
  clip_id: string;
  path: string;
  encoder: string;
  created_at: number;
}

// --- библиотека ---

export type AssetKind = "font" | "video" | "audio" | "image";

export interface Asset {
  sha256: string;
  ref: string;
  kind: AssetKind;
  ext: string;
  orig_name: string;
  bytes: number;
  duration_ms: number | null;
  width: number | null;
  height: number | null;
  font_family: string | null;
  normalized: boolean;
  created_at: number;
}

export interface AssetImport {
  asset: Asset;
  created: boolean;
  job_id: string | null;
}

/** Тело шаблона: проект без `source` и без реплик. */
export type TemplateBody = Omit<Project, "source" | "subtitles"> & {
  subtitles: { style: SubtitleStyle };
};

export interface TemplateRow {
  id: string;
  name: string;
  origin: "builtin" | "local" | "pack";
  body: TemplateBody;
  is_default: boolean;
  created_at: number;
  updated_at: number;
}

export interface EncoderResult {
  name: string;
  ok: boolean;
  seconds: number;
  error: string | null;
}

export interface Encoders {
  results: EncoderResult[];
  best: string | null;
  checked_at: number | null;
  active: string;
}
