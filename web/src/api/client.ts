const TOKEN_KEY = "scml.api.token.session";
const UNAUTHORIZED_EVENT = "scml:unauthorized";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, requestId = "", details: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

type RequestOptions = {
  method?: "GET" | "POST";
  body?: unknown;
  timeoutMs?: number;
};

export function getToken(): string {
  return sessionStorage.getItem(TOKEN_KEY) || "";
}

export function setToken(token: string): void {
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  else sessionStorage.removeItem(TOKEN_KEY);
}

export function onUnauthorized(listener: () => void): () => void {
  window.addEventListener(UNAUTHORIZED_EVENT, listener);
  return () => window.removeEventListener(UNAUTHORIZED_EVENT, listener);
}

function queryString(query?: Record<string, string | number | null | undefined>): string {
  if (!query) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

export async function apiFetch<T>(
  path: string,
  queryOrOptions?: Record<string, string | number | null | undefined>,
  requestOptions: RequestOptions = {},
): Promise<T> {
  const { method = "GET", body, timeoutMs = 20_000 } = requestOptions;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const requestId = crypto.randomUUID();
  const token = getToken();
  const headers: Record<string, string> = { "X-Request-Id": requestId };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";

  try {
    const response = await fetch(`${path}${method === "GET" ? queryString(queryOrOptions) : ""}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
    const text = await response.text();
    let data: unknown = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { message: text };
      }
    }
    if (!response.ok) {
      const envelope = (data || {}) as {
        error?: { code?: string; message?: string; request_id?: string; details?: unknown };
        message?: string;
      };
      const error = envelope.error || {};
      if (response.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      throw new ApiError(
        response.status,
        error.code || `http_${response.status}`,
        error.message || envelope.message || `请求失败（${response.status}）`,
        error.request_id || response.headers.get("X-Request-Id") || requestId,
        error.details,
      );
    }
    return data as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError(0, "timeout", `请求超过 ${Math.round(timeoutMs / 1000)} 秒，已停止等待`, requestId);
    }
    throw new ApiError(
      0,
      "network_error",
      "连不上管理 API。请确认 api.server 已在 127.0.0.1:8790 启动。",
      requestId,
    );
  } finally {
    window.clearTimeout(timer);
  }
}

export function post<T>(path: string, body: unknown, timeoutMs = 90_000): Promise<T> {
  return apiFetch<T>(path, undefined, { method: "POST", body, timeoutMs });
}
