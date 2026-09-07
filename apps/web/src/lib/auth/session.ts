import "server-only";

import { cookies } from "next/headers";

import { createApiClient } from "@/lib/api/client";
import { networkFailure, toApiFailure, type ApiFailure } from "@/lib/api/errors";
import type { TokenPair } from "@/lib/api/types";

import {
  ACCESS_TOKEN_COOKIE,
  REFRESH_TOKEN_COOKIE,
  clearedTokenCookies,
  tokenCookies,
} from "./tokens";

/**
 * Читання і запис сесії в куках.
 *
 * Записувати куки Next.js дозволяє **тільки** в Route Handler-ах і Server
 * Actions — під час рендеру RSC це виняток. Тому кожна функція, яка пише,
 * названа явно (`persistSession`, `dropSession`), і викликається лише звідти.
 * Проактивне оновлення токена під час навігації робить middleware.
 */

export interface Session {
  accessToken: string | undefined;
  refreshToken: string | undefined;
}

export async function readSession(): Promise<Session> {
  const store = await cookies();
  return {
    accessToken: store.get(ACCESS_TOKEN_COOKIE)?.value,
    refreshToken: store.get(REFRESH_TOKEN_COOKIE)?.value,
  };
}

export async function persistSession(tokens: TokenPair): Promise<void> {
  const store = await cookies();
  for (const cookie of tokenCookies(tokens)) {
    store.set(cookie.name, cookie.value, cookie.options);
  }
}

export async function dropSession(): Promise<void> {
  const store = await cookies();
  for (const cookie of clearedTokenCookies()) {
    store.set(cookie.name, cookie.value, cookie.options);
  }
}

export type LoginResult = { ok: true; tokens: TokenPair } | { ok: false; failure: ApiFailure };

/**
 * Результат `POST /auth/login`, у якого з'явилася третя гілка.
 *
 * Бекенд від хвилі 2FA відповідає на логін **розрізнюваним об'єднанням**:
 * `mfa_required: false` — пара токенів (як завжди), `mfa_required: true` —
 * лише короткоживучий челендж, який треба обміняти на токени в
 * `POST /auth/login/mfa`.
 *
 * ⚠️ **Другий крок у інтерфейсі ще не зроблений — це наступна задача.** Поки
 * його немає, ця гілка чесно доїжджає сюди окремим варіантом і не змішується
 * з успіхом: тип не дозволяє випадково покласти в куку токени, яких у
 * відповіді немає. Саме заради цієї гарантії бекенд і зроблено об'єднанням, а
 * не однією схемою з необов'язковими полями.
 */
export type LoginOutcome = LoginResult | { ok: false; mfaRequired: true; mfaToken: string };

/** `POST /auth/login`. Куки не пише — це робить викликач. */
export async function login(email: string, password: string): Promise<LoginOutcome> {
  try {
    const { data, error, response } = await createApiClient().POST("/auth/login", {
      body: { email, password },
    });
    if (data) {
      // Звуження за літеральним полем — те, заради чого контракт зроблено
      // об'єднанням: доти, доки ознака не перевірена, полів `data` немає.
      if (data.mfa_required) {
        return { ok: false, mfaRequired: true, mfaToken: data.mfa_token };
      }
      return { ok: true, tokens: data };
    }
    return { ok: false, failure: toApiFailure(response.status, error) };
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/**
 * `POST /auth/restore` — повернути видалений акаунт і одразу опинитися в сесії.
 *
 * Окремий маршрут бекенду, а не `login` з прапорцем: вхід у видалений акаунт
 * навмисно **не** відновлює його мовчки — людина має підтвердити, що саме цього
 * й хотіла (див. `account_deleted` у формі входу). Куки не пише: це робить
 * викликач, як і в логіні.
 */
export async function restoreAccount(email: string, password: string): Promise<LoginResult> {
  try {
    const { data, error, response } = await createApiClient().POST("/auth/restore", {
      body: { email, password },
    });
    if (data) {
      return { ok: true, tokens: data };
    }
    return { ok: false, failure: toApiFailure(response.status, error) };
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/** `POST /auth/register`. Токенів не видає — після нього треба логінитися.
 *
 * Тип результату — `LoginOutcome`, а не `LoginResult`, бо всередині він
 * робить саме логін. Гілка «потрібен другий крок» тут недосяжна на практиці
 * (щойно зареєстрований акаунт 2FA не має), але вигадувати їй окремий тип
 * означало б стверджувати це в системі типів, а гарантії такої немає.
 */
export async function register(email: string, password: string): Promise<LoginOutcome> {
  try {
    const { error, response } = await createApiClient().POST("/auth/register", {
      body: { email, password },
    });
    if (response.ok) {
      // Реєстрація одразу переходить у логін: просити щойно введений пароль
      // удруге — це зайвий крок і нічого не дає.
      return login(email, password);
    }
    return { ok: false, failure: toApiFailure(response.status, error) };
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/** `POST /auth/logout` — гасить обидва токени на бекенді. Помилку ігноруємо навмисно. */
export async function revokeSession(session: Session): Promise<void> {
  if (!session.accessToken) {
    return;
  }
  try {
    await createApiClient(session.accessToken).POST("/auth/logout", {
      body: { refresh_token: session.refreshToken ?? null },
    });
  } catch {
    // Якщо бекенд недоступний — усе одно стираємо куки: локально користувач
    // вийшов. Токен помре сам, коли спливе його `exp`.
  }
}
