/**
 * Тонкий клієнт до backend-API.
 *
 * URL різний залежно від того, звідки йде запит:
 *  - server-side (RSC у контейнері `web`) — внутрішнє DNS-ім'я docker-мережі
 *    (`API_INTERNAL_URL`, напр. http://api:8000);
 *  - браузер — публічний URL (`NEXT_PUBLIC_API_URL`, напр. http://localhost:8000).
 */

const DEFAULT_PUBLIC_API_URL = "http://localhost:8000";
const REQUEST_TIMEOUT_MS = 5000;

export function apiBaseUrl(): string {
  const publicUrl = process.env.NEXT_PUBLIC_API_URL ?? DEFAULT_PUBLIC_API_URL;
  if (typeof window !== "undefined") {
    return publicUrl;
  }
  return process.env.API_INTERNAL_URL ?? publicUrl;
}

export interface ComponentHealth {
  status: "ok" | "error";
  latency_ms: number | null;
  error: string | null;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  environment: string;
  version: string;
  components: Record<string, ComponentHealth>;
}

/**
 * `reachable` означає лише «API відповів». Здоровий він чи ні — це
 * `data.status` / `httpStatus` (деградований бекенд віддає 503 з тілом).
 */
export type HealthResult =
  | { reachable: true; httpStatus: number; url: string; data: HealthResponse }
  | { reachable: false; url: string; error: string };

export async function fetchHealth(): Promise<HealthResult> {
  const url = `${apiBaseUrl()}/health`;
  try {
    const response = await fetch(url, {
      cache: "no-store",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    const data = (await response.json()) as HealthResponse;
    return { reachable: true, httpStatus: response.status, url, data };
  } catch (error) {
    return {
      reachable: false,
      url,
      error: error instanceof Error ? error.message : String(error),
    };
  }
}
