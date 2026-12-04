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
  | "internal";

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
