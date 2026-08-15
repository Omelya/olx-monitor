import "server-only";

import createClient from "openapi-fetch";

import { internalApiBaseUrl } from "./base-url";
import type { paths } from "./schema";

/**
 * Типізований клієнт до бекенду. Живе **тільки на сервері**: усі запити до API
 * йдуть із Node-процесу Next.js, бо саме там лежать httpOnly-куки з токенами.
 * Браузер ходить лише у власні Route Handler-и та Server Actions.
 *
 * Звідси й базовий URL — внутрішнє DNS-ім'я docker-мережі (`API_INTERNAL_URL`),
 * а не публічний `NEXT_PUBLIC_API_URL`.
 */

/**
 * @param accessToken JWT для `Authorization`. Без нього клієнт анонімний —
 *   таким ходять лише `/auth/*`.
 */
export function createApiClient(accessToken?: string) {
  return createClient<paths>({
    baseUrl: internalApiBaseUrl(),
    // Дані користувача не кешуються ні в fetch-кеші Next.js, ні між запитами.
    cache: "no-store",
    headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
  });
}

export type ApiClient = ReturnType<typeof createApiClient>;
