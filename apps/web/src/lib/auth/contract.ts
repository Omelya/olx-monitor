import type { FieldErrors } from "@/lib/api/errors";

/**
 * Контракт між формами входу/реєстрації і власними Route Handler-ами
 * (`/api/auth/*`). Токенів у відповіді немає й бути не може: вони лягають у
 * httpOnly-куки, до яких JS у браузері не має доступу.
 */
export type AuthEndpointResult =
  { ok: true } | { ok: false; code: string; message: string; fieldErrors?: FieldErrors };

/** Текст на випадок, коли навіть відповідь Route Handler-а не вдалося прочитати. */
export const AUTH_FALLBACK_ERROR = "Не вдалося зв'язатися із сервером. Спробуйте ще раз.";

/**
 * Машиночитний код, яким Route Handler входу каже формі: «потрібен другий крок».
 *
 * Форма не показує його текстом — вона веде людину на екран уведення коду
 * (`MFA_ROUTE`). Челендж при цьому вже лежить у власній httpOnly-куці, яку
 * поставив сам Route Handler: у тілі відповіді його немає й бути не може —
 * рівно з тієї ж причини, з якої тут немає токенів.
 */
export const MFA_REQUIRED_CODE = "mfa_required";
