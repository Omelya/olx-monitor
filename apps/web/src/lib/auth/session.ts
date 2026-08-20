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

/** `POST /auth/login`. Куки не пише — це робить викликач. */
export async function login(email: string, password: string): Promise<LoginResult> {
  try {
    const { data, error, response } = await createApiClient().POST("/auth/login", {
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

/** `POST /auth/register`. Токенів не видає — після нього треба логінитися. */
export async function register(email: string, password: string): Promise<LoginResult> {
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
