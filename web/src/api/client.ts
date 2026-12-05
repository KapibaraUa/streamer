import type {
  Asset,
  AssetImport,
  AssetKind,
  Channel,
  ChannelIn,
  ChannelPatch,
  Clip,
  ClipStatus,
  Encoders,
  ErrorBody,
  ExportRow,
  Health,
  Job,
  ProjectEnvelope,
  Project,
  Settings,
  TemplateBody,
  TemplateRow,
  TimeMapData,
  Waveform,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, body: ErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.error;
  }
}

async function raw(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  const form = body instanceof FormData;
  const res = await fetch(path, {
    method,
    signal,
    credentials: "same-origin",
    headers: body === undefined || form ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : form ? body : JSON.stringify(body),
  });
  if (!res.ok) {
    let err: ErrorBody = { error: "http_error", message: res.statusText };
    try {
      err = (await res.json()) as ErrorBody;
    } catch {
      // ответ не JSON — оставляем текст статуса
    }
    throw new ApiError(res.status, err);
  }
  return res;
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await raw(method, path, body, signal);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  health: () => request<Health>("GET", "/api/health"),
  getSettings: () => request<Settings>("GET", "/api/settings"),
  putSettings: (patch: Partial<Settings>) => request<Settings>("PUT", "/api/settings", patch),

  listChannels: () => request<Channel[]>("GET", "/api/channels"),
  addChannel: (body: ChannelIn) => request<Channel>("POST", "/api/channels", body),
  patchChannel: (id: number, patch: ChannelPatch) =>
    request<Channel>("PATCH", `/api/channels/${id}`, patch),
  deleteChannel: (id: number) => request<{ ok: boolean }>("DELETE", `/api/channels/${id}`),
  grab: (id: number, seconds: number) =>
    request<{ clip_id: string }>("POST", `/api/channels/${id}/grab`, { seconds }),

  listClips: (statuses?: ClipStatus[]) =>
    request<Clip[]>("GET", `/api/clips${statuses ? `?status=${statuses.join(",")}` : ""}`),
  getClip: (id: string) => request<Clip>("GET", `/api/clips/${id}`),
  patchClip: (id: string, status: "opened" | "discarded") =>
    request<Clip>("PATCH", `/api/clips/${id}`, { status }),
  deleteClip: (id: string) => request<{ ok: boolean }>("DELETE", `/api/clips/${id}`),
  waveform: (id: string) => request<Waveform>("GET", `/api/clips/${id}/waveform`),
  timemap: (id: string) => request<TimeMapData>("GET", `/api/clips/${id}/timemap`),
  getProject: (id: string) => request<ProjectEnvelope>("GET", `/api/clips/${id}/project`),
  putProject: (id: string, revision: number, project: Project, signal?: AbortSignal) =>
    request<ProjectEnvelope>("PUT", `/api/clips/${id}/project`, { revision, project }, signal),
  mediaUrl: (id: string, name: "source.mp4" | "proxy.mp4" | "preview.mp4" = "source.mp4") =>
    `/api/clips/${id}/media/${name}`,

  /** JPEG композиции; проект не сохраняется. */
  snapshot: async (id: string, tMs: number, project: Project, signal?: AbortSignal) =>
    (await raw("POST", `/api/clips/${id}/snapshot`, { t_ms: tMs, project }, signal)).blob(),
  render: (id: string, kind: "preview" | "export" | "proxy") =>
    request<{ job_id: string }>("POST", `/api/clips/${id}/${kind}`),
  getJob: (jobId: string) => request<Job>("GET", `/api/jobs/${jobId}`),
  listJobs: (clipId: string, active = false) =>
    request<Job[]>("GET", `/api/jobs?clip_id=${encodeURIComponent(clipId)}&active=${active}`),
  cancelJob: (jobId: string) => request<{ ok: boolean }>("DELETE", `/api/jobs/${jobId}`),
  clipExports: (id: string) => request<ExportRow[]>("GET", `/api/clips/${id}/exports`),
  reveal: (exportId: number) =>
    request<{ ok: boolean }>("POST", `/api/exports/${exportId}/reveal`),

  listAssets: (kind?: AssetKind) =>
    request<Asset[]>("GET", `/api/assets${kind ? `?kind=${kind}` : ""}`),
  uploadAsset: (file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return request<AssetImport>("POST", "/api/assets", form);
  },
  deleteAsset: (sha: string) => request<{ ok: boolean }>("DELETE", `/api/assets/${sha}`),
  thumbUrl: (sha: string) => `/api/assets/${sha}/thumb`,

  listTemplates: () => request<TemplateRow[]>("GET", "/api/templates"),
  createTemplate: (name: string, body: TemplateBody) =>
    request<TemplateRow>("POST", "/api/templates", { name, body }),
  updateTemplate: (id: string, patch: { name?: string; body?: TemplateBody; make_default?: boolean }) =>
    request<TemplateRow>("PUT", `/api/templates/${id}`, patch),
  deleteTemplate: (id: string) => request<{ ok: boolean }>("DELETE", `/api/templates/${id}`),

  encoders: () => request<Encoders>("GET", "/api/settings/encoders"),
  probeEncoders: () => request<Encoders>("POST", "/api/settings/encoders/probe"),
};
