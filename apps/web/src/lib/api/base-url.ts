/**
 * Базовий URL бекенду для серверних запитів.
 *
 * Окремий модуль (а не частина `client.ts`), бо його імпортує ще й middleware:
 * там не можна тягнути ні `server-only`, ні важкий клієнт.
 *
 * ⚠️ Middleware виконується в edge-рантаймі, де Next.js підставляє
 * `process.env.*` під час збірки. У dev-режимі значення читається на льоту, у
 * production-образі — вшивається. Дефолт нижче збігається з `API_INTERNAL_URL`
 * із docker-compose, тому обидва режими працюють.
 */

const DEFAULT_INTERNAL_API_URL = "http://api:8000";

export function internalApiBaseUrl(): string {
  return (
    process.env.API_INTERNAL_URL ?? process.env.NEXT_PUBLIC_API_URL ?? DEFAULT_INTERNAL_API_URL
  );
}
