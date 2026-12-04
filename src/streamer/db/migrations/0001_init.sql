-- Схема v1. Времена — INTEGER, UTC мс; JSON — TEXT.

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE channels (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    platform         TEXT    NOT NULL CHECK (platform IN ('twitch', 'kick')),
    slug             TEXT    NOT NULL,
    url              TEXT    NOT NULL,
    display_name     TEXT    NOT NULL,
    quality_prefs    TEXT    NOT NULL DEFAULT '["1080p60","1080p","720p60","best"]',
    language         TEXT,
    chat_enabled     INTEGER NOT NULL DEFAULT 1,
    kick_chatroom_id INTEGER,
    enabled          INTEGER NOT NULL DEFAULT 1,
    created_at       INTEGER NOT NULL,
    UNIQUE (platform, slug)
);

CREATE TABLE capture_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    started_at  INTEGER NOT NULL,
    ended_at    INTEGER,
    time_approx INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE segments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id    INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    session_id    INTEGER NOT NULL REFERENCES capture_sessions(id) ON DELETE CASCADE,
    media_seq     INTEGER NOT NULL,
    stream_ms     INTEGER NOT NULL,
    duration_ms   INTEGER NOT NULL,
    path          TEXT    NOT NULL,
    bytes         INTEGER NOT NULL,
    init_path     TEXT,
    discontinuity INTEGER NOT NULL DEFAULT 0,
    gap_before    TEXT CHECK (gap_before IN ('ad', 'lost', 'reconnect')),
    UNIQUE (session_id, media_seq)
);
CREATE INDEX segments_channel_time ON segments (channel_id, stream_ms);

CREATE TABLE clips (
    id              TEXT PRIMARY KEY,
    channel_id      INTEGER REFERENCES channels(id) ON DELETE SET NULL,
    channel_name    TEXT    NOT NULL,
    kind            TEXT    NOT NULL CHECK (kind IN ('manual', 'auto')),
    status          TEXT    NOT NULL CHECK (status IN ('candidate', 'opened', 'exported', 'discarded')),
    window_start_ms INTEGER NOT NULL,
    window_end_ms   INTEGER NOT NULL,
    reasons         TEXT    NOT NULL DEFAULT '[]',
    codec           TEXT,
    width           INTEGER,
    height          INTEGER,
    sample_rate     INTEGER,
    bytes           INTEGER NOT NULL DEFAULT 0,
    needs_proxy     INTEGER NOT NULL DEFAULT 0,
    subs_edited     INTEGER NOT NULL DEFAULT 0,
    revision        INTEGER NOT NULL DEFAULT 0,
    stt_status      TEXT    NOT NULL DEFAULT 'none' CHECK (stt_status IN
                    ('none', 'queued', 'running', 'done', 'waiting_retry', 'failed', 'no_key', 'no_budget')),
    created_at      INTEGER NOT NULL,
    expires_at      INTEGER
);
CREATE INDEX clips_status ON clips (status, created_at);

CREATE TABLE signals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    clip_id    TEXT REFERENCES clips(id) ON DELETE SET NULL,
    kind       TEXT    NOT NULL CHECK (kind IN ('chat', 'audio')),
    stream_ms  INTEGER NOT NULL,
    strength   REAL    NOT NULL,
    details    TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX signals_channel_time ON signals (channel_id, stream_ms);

CREATE TABLE assets (
    sha256      TEXT PRIMARY KEY,
    kind        TEXT    NOT NULL CHECK (kind IN ('font', 'video', 'audio', 'image')),
    ext         TEXT    NOT NULL,
    orig_name   TEXT    NOT NULL,
    bytes       INTEGER NOT NULL,
    duration_ms INTEGER,
    width       INTEGER,
    height      INTEGER,
    font_family TEXT,
    normalized  INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);

CREATE TABLE templates (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    body       TEXT NOT NULL,
    origin     TEXT NOT NULL CHECK (origin IN ('builtin', 'local', 'pack')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT    NOT NULL CHECK (kind IN ('preview', 'proxy', 'export', 'stt', 'normalize_asset')),
    clip_id     TEXT REFERENCES clips(id) ON DELETE CASCADE,
    payload     TEXT    NOT NULL DEFAULT '{}',
    priority    INTEGER NOT NULL,
    status      TEXT    NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    progress    REAL    NOT NULL DEFAULT 0,
    error       TEXT,
    created_at  INTEGER NOT NULL,
    started_at  INTEGER,
    finished_at INTEGER
);
CREATE INDEX jobs_status ON jobs (status, priority);

CREATE TABLE api_usage (
    day           TEXT    NOT NULL,
    provider      TEXT    NOT NULL,
    audio_seconds REAL    NOT NULL DEFAULT 0,
    requests      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, provider)
);

CREATE TABLE exports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id     TEXT    NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
    path        TEXT    NOT NULL,
    encoder     TEXT    NOT NULL,
    seed        INTEGER NOT NULL,
    uniq_values TEXT    NOT NULL DEFAULT '{}',
    edl         TEXT    NOT NULL,
    created_at  INTEGER NOT NULL
);
