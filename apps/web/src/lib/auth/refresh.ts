import { internalApiBaseUrl } from "@/lib/api/base-url";
import type { TokenPair } from "@/lib/api/types";

/**
 * `POST /auth/refresh` голим `fetch`-ем.
 *
 * Чому не згенерованим клієнтом: цю функцію викликає ще й middleware, а він
 * виконується в edge-рантаймі — туди не можна тягнути модулі з `server-only`.
 * Запит елементарний, а типізація відповіді все одно зі згенерованої схеми.
 */

export type RefreshOutcome =
  /** Пару оновлено. Старий refresh уже не працює — бекенд його погасив. */
  | { status: "renewed"; tokens: TokenPair }
  /** Бекенд відповів і refresh не прийняв: прострочений, відкликаний або вже використаний. */
  | { status: "rejected" }
  /** До бекенду не достукалися. Сесія, найімовірніше, жива — стирати куки не можна. */
  | { status: "unavailable" };

export async function requestTokenRefresh(refreshToken: string): Promise<RefreshOutcome> {
  let response: Response;
  try {
    response = await fetch(`${internalApiBaseUrl()}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
    });
  } catch {
    return { status: "unavailable" };
  }

  if (!response.ok) {
    return { status: "rejected" };
  }
  try {
    return { status: "renewed", tokens: (await response.json()) as TokenPair };
  } catch {
    return { status: "unavailable" };
  }
}
