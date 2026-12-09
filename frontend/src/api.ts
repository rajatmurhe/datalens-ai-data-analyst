import type { Dashboard, Health, SessionState } from "./types";

const API_KEY = import.meta.env.VITE_API_KEY as string | undefined;

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

function headers(extra: Record<string, string> = {}): Record<string, string> {
  return { ...(API_KEY ? { "X-API-Key": API_KEY } : {}), ...extra };
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, { ...init, headers: headers(init.headers as Record<string, string>) });
  if (!res.ok) {
    let code = "http_error";
    let message = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      code = body?.error?.code ?? code;
      message = body?.error?.message ?? message;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, code, message);
  }
  return res.json() as Promise<T>;
}

export interface UploadResult {
  filename: string;
  ok: boolean;
  table?: string;
  rows?: number;
  columns?: number;
  error?: string;
  warnings?: string[];
}

export const api = {
  health: () => request<Health>("/api/health"),
  createSession: () => request<SessionState>("/api/sessions", { method: "POST" }),
  getSession: (id: string) => request<SessionState>(`/api/sessions/${id}`),
  loadSamples: (id: string) =>
    request<SessionState & { results: UploadResult[] }>(`/api/sessions/${id}/sample`, { method: "POST" }),
  upload: (id: string, files: File[]) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    return request<SessionState & { results: UploadResult[] }>(`/api/sessions/${id}/files`, {
      method: "POST",
      body: form,
    });
  },
  deleteTable: (id: string, table: string) =>
    request<SessionState>(`/api/sessions/${id}/tables/${encodeURIComponent(table)}`, { method: "DELETE" }),
  preview: (id: string, table: string) =>
    request<{ columns: string[]; rows: unknown[][]; total_rows: number }>(
      `/api/sessions/${id}/tables/${encodeURIComponent(table)}/preview?limit=100`,
    ),
  dashboard: (id: string, table?: string) =>
    request<Dashboard>(`/api/sessions/${id}/dashboard${table ? `?table=${encodeURIComponent(table)}` : ""}`),
  exportUrl: (id: string, format: "md" | "html") => `/api/sessions/${id}/export?format=${format}`,
};

/** POST a question and consume the Server-Sent Events stream. */
export async function streamChat(
  sessionId: string,
  question: string,
  onEvent: (type: string, data: any) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/sessions/${sessionId}/chat`, {
    method: "POST",
    headers: headers({ "Content-Type": "application/json" }),
    body: JSON.stringify({ question }),
    signal,
  });
  if (!res.ok || !res.body) {
    let message = `${res.status} ${res.statusText}`;
    try {
      message = (await res.json())?.error?.message ?? message;
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, "chat_failed", message);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      let type = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) type = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent(type, JSON.parse(data));
    }
  }
}
