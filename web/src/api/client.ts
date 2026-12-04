import type { ErrorBody, Health, Settings } from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, body: ErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.error;
  }
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(path, {
    method,
    signal,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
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
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  health: () => request<Health>("GET", "/api/health"),
  getSettings: () => request<Settings>("GET", "/api/settings"),
  putSettings: (patch: Partial<Settings>) => request<Settings>("PUT", "/api/settings", patch),
};
