"use client";

import { AUTH_FALLBACK_ERROR, type AuthEndpointResult } from "@/lib/auth/contract";

/**
 * Спільна частина форм входу й реєстрації: POST у власний Route Handler і
 * розбір відповіді.
 *
 * Форма ходить у `/api/auth/*`, а не напряму в бекенд, бо тільки серверна
 * частина Next.js може покласти токен у httpOnly-куку.
 *
 * @param setFieldError підсвітити конкретне поле форми; викликається для
 *   кожної помилки з `fieldErrors`.
 * @returns `message: null`, якщо помилку вже показано під полем — тоді дублювати
 *   її загальним текстом угорі форми не треба.
 */
export async function submitAuthForm(
  endpoint: string,
  payload: unknown,
  setFieldError: (field: string, message: string) => void,
): Promise<{ ok: true } | { ok: false; message: string | null }> {
  let result: AuthEndpointResult;
  try {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    result = (await response.json()) as AuthEndpointResult;
  } catch {
    return { ok: false, message: AUTH_FALLBACK_ERROR };
  }

  if (result.ok) {
    return { ok: true };
  }

  const fieldErrors = Object.entries(result.fieldErrors ?? {});
  for (const [field, message] of fieldErrors) {
    setFieldError(field, message);
  }

  return { ok: false, message: fieldErrors.length > 0 ? null : result.message };
}
