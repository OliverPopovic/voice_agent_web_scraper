// Thin fetch wrapper. All requests use relative /api/v1 URLs (served by nginx or the Vite proxy).

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryable: boolean;
  readonly requestId: string | null;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, retryable: boolean, requestId: string | null, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryable = retryable;
    this.requestId = requestId;
    this.details = details;
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string; retryable?: boolean; details?: unknown };
  request_id?: string;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
  let body: string | undefined;
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { method: options.method ?? "GET", headers, body, signal: options.signal });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "NETWORK_ERROR", "The server could not be reached.", true, null);
  }

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const envelope = (payload ?? {}) as ErrorEnvelope;
    throw new ApiError(
      response.status,
      envelope.error?.code ?? "HTTP_ERROR",
      envelope.error?.message ?? `Request failed with status ${response.status}.`,
      envelope.error?.retryable ?? response.status >= 500,
      envelope.request_id ?? response.headers.get("X-Request-ID"),
      envelope.error?.details,
    );
  }
  return payload as T;
}

export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const ref = error.requestId ? ` (request ${error.requestId})` : "";
    return `${error.message} [${error.code}]${ref}`;
  }
  if (error instanceof Error) return error.message;
  return "Unexpected error.";
}
