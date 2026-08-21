import "server-only";

import { redirect } from "next/navigation";

import { requestTokenRefresh } from "@/lib/auth/refresh";
import { dropSession, persistSession, readSession, type Session } from "@/lib/auth/session";
import { isTokenUsable } from "@/lib/auth/tokens";

import { createApiClient, type ApiClient } from "./client";
import { networkFailure, parseRetryAfter, toApiFailure, type ApiFailure } from "./errors";

/**
 * Два способи сходити в API з авторизацією.
 *
 * `apiQuery` — для читання під час рендеру RSC. Куки під час рендеру Next.js
 * писати не дає, тому оновити токен тут неможливо: якщо прийшов 401, сесія
 * справді скінчилася і залишається редірект на `/login`. Проактивно токен
 * оновлює middleware, тому до цієї гілки доходить рідко.
 *
 * `apiMutate` — для Server Actions і Route Handler-ів. Тут куки писати можна,
 * тому на 401 робиться одна спроба оновити пару токенів і повторити запит.
 */

export type ApiResult<T> = { ok: true; data: T } | { ok: false; failure: ApiFailure };

/** Форма результату openapi-fetch, звужена до того, що нас цікавить. */
interface FetchOutcome<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

type ApiCall<T> = (client: ApiClient) => Promise<FetchOutcome<T>>;

const SESSION_EXPIRED_REDIRECT = "/login?reason=expired";

function unauthenticated(): ApiFailure {
  return {
    status: 401,
    code: "unauthorized",
    message: "Сесія завершилася. Увійдіть ще раз.",
    fieldErrors: {},
  };
}

function toResult<T>(outcome: FetchOutcome<T>): ApiResult<T> {
  if (outcome.response.ok) {
    // 204 приходить без тіла — тоді `data` порожня, і це не помилка.
    return { ok: true, data: outcome.data as T };
  }
  const failure = toApiFailure(outcome.response.status, outcome.error);
  // `Retry-After` живе в заголовках, а не в тілі, тож дістати його можна лише
  // тут — далі `ApiFailure` їде вже без `Response`.
  const retryAfter = parseRetryAfter(outcome.response.headers.get("Retry-After"));
  return { ok: false, failure: retryAfter === undefined ? failure : { ...failure, retryAfter } };
}

/**
 * Оновити пару токенів і зберегти її в куках.
 *
 * Куки стираються тільки коли бекенд явно відмовив: якщо він просто недоступний,
 * сесія, найімовірніше, жива, і викидати з неї користувача через мережевий збій
 * не можна.
 *
 * @returns новий access-токен або `null`, якщо оновити не вдалося.
 */
async function refreshAndPersist(refreshToken: string | undefined): Promise<string | null> {
  if (!refreshToken) {
    return null;
  }
  const outcome = await requestTokenRefresh(refreshToken);
  if (outcome.status === "renewed") {
    await persistSession(outcome.tokens);
    return outcome.tokens.access_token;
  }
  if (outcome.status === "rejected") {
    await dropSession();
  }
  return null;
}

/** Придатний access-токен: наявний або щойно оновлений. */
async function ensureAccessToken(session: Session): Promise<string | null> {
  if (isTokenUsable(session.accessToken)) {
    return session.accessToken;
  }
  return refreshAndPersist(session.refreshToken);
}

/** Читання під час рендеру. На протухлій сесії — редірект на `/login`. */
export async function apiQuery<T>(call: ApiCall<T>): Promise<ApiResult<T>> {
  const session = await readSession();
  if (!isTokenUsable(session.accessToken)) {
    redirect(SESSION_EXPIRED_REDIRECT);
  }

  try {
    const outcome = await call(createApiClient(session.accessToken));
    if (outcome.response.status === 401) {
      redirect(SESSION_EXPIRED_REDIRECT);
    }
    return toResult(outcome);
  } catch (error) {
    // `redirect()` кидає власну помилку-сигнал — її треба пропустити далі,
    // інакше редірект перетвориться на «мережеву помилку».
    if (isRedirectError(error)) {
      throw error;
    }
    return { ok: false, failure: networkFailure(error) };
  }
}

/**
 * Зміна даних із Server Action чи Route Handler-а.
 * На 401 — одна спроба оновити токен і повторити запит.
 */
export async function apiMutate<T>(call: ApiCall<T>): Promise<ApiResult<T>> {
  const session = await readSession();
  const accessToken = await ensureAccessToken(session);
  if (!accessToken) {
    // Куки вже стерті всередині `refreshAndPersist`, якщо бекенд відмовив.
    return { ok: false, failure: unauthenticated() };
  }

  try {
    const outcome = await call(createApiClient(accessToken));
    if (outcome.response.status !== 401) {
      return toResult(outcome);
    }

    // Токен виглядав живим, але бекенд його не прийняв: могли відкликати
    // (logout з іншого пристрою) або перезапустити API з новим секретом.
    const retryToken = await refreshAndPersist((await readSession()).refreshToken);
    if (!retryToken) {
      return { ok: false, failure: unauthenticated() };
    }
    return toResult(await call(createApiClient(retryToken)));
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/**
 * Запит без автентифікації — для маршрутів, де доказом є не сесія, а код у
 * посиланні (підтвердження пошти, відписка).
 *
 * Токен сюди не додається навмисно: лист відкривають у поштовому клієнті, де
 * сесії немає, а спроба оновити її на цій сторінці спалила б refresh-токен
 * людини, яка просто перейшла за посиланням.
 */
export async function apiPublic<T>(call: ApiCall<T>): Promise<ApiResult<T>> {
  try {
    return toResult(await call(createApiClient()));
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/** Next.js сигналізує про редірект винятком — розпізнаємо його за `digest`. */
function isRedirectError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "digest" in error &&
    typeof (error as { digest: unknown }).digest === "string" &&
    (error as { digest: string }).digest.startsWith("NEXT_REDIRECT")
  );
}
