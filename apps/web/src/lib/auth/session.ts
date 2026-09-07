import "server-only";

import { cookies } from "next/headers";

import { createApiClient } from "@/lib/api/client";
import { networkFailure, toApiFailure, type ApiFailure } from "@/lib/api/errors";
import type { TokenPair } from "@/lib/api/types";

import { toLoginOutcome } from "./login-outcome";

import {
  ACCESS_TOKEN_COOKIE,
  MFA_CHALLENGE_COOKIE,
  REFRESH_TOKEN_COOKIE,
  clearedMfaChallengeCookie,
  clearedTokenCookies,
  mfaChallengeCookie,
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

/**
 * Челендж другого кроку — окреме короткоживуче сховище, а не сесія.
 *
 * Три функції поруч із сесійними, але навмисно **не** всередині них: усе, що
 * читає й пише челендж, має бути видно окремим іменем. Причина — у докстрінгу
 * `MFA_CHALLENGE_COOKIE`: цей токен виглядає придатним для воротаря, тож
 * випадкове «а покладімо його разом із рештою» мовчки вимкнуло б другий
 * фактор.
 */
export async function readMfaChallenge(): Promise<string | undefined> {
  return (await cookies()).get(MFA_CHALLENGE_COOKIE)?.value;
}

export async function persistMfaChallenge(token: string, expiresIn: number): Promise<void> {
  const cookie = mfaChallengeCookie(token, expiresIn);
  (await cookies()).set(cookie.name, cookie.value, cookie.options);
}

/** Стерти челендж: після вдалого другого кроку або коли людина почала вхід заново. */
export async function dropMfaChallenge(): Promise<void> {
  const cookie = clearedMfaChallengeCookie();
  (await cookies()).set(cookie.name, cookie.value, cookie.options);
}

export type LoginResult = { ok: true; tokens: TokenPair } | { ok: false; failure: ApiFailure };

/**
 * Результат `POST /auth/login`, у якого три гілки замість двох.
 *
 * Бекенд від хвилі 2FA відповідає на логін **розрізнюваним об'єднанням**:
 * `mfa_required: false` — пара токенів (як завжди), `mfa_required: true` —
 * лише короткоживучий челендж, який треба обміняти на токени в
 * `POST /auth/login/mfa`.
 *
 * 🔴 **Гілка челенджа має `ok: false`, і це не описка.** «Успіх» тут означав
 * би сесію, а сесії ще немає: людина довела лише знання пароля. Тип не
 * дозволяє випадково покласти в куку токени, яких у відповіді немає, — саме
 * заради цієї гарантії бекенд і зроблено об'єднанням, а не однією схемою з
 * необов'язковими полями.
 *
 * `expiresIn` їде разом із токеном тому, що саме він задає час життя куки
 * челенджа: пережити токен вона не має права (див. `mfaChallengeCookie`).
 */
export type LoginOutcome =
  LoginResult | { ok: false; mfaRequired: true; mfaToken: string; expiresIn: number };

/** `POST /auth/login`. Куки не пише — це робить викликач. */
export async function login(email: string, password: string): Promise<LoginOutcome> {
  try {
    const { data, error, response } = await createApiClient().POST("/auth/login", {
      body: { email, password },
    });
    if (data) {
      // Розбір двох форм відповіді живе в чистому `./login-outcome.ts` — там
      // його перевіряють тести, бо переплутані гілки мовчки вимкнули б другий
      // фактор (див. докстрінг там).
      const outcome = toLoginOutcome(data);
      if (outcome.kind === "challenge") {
        return {
          ok: false,
          mfaRequired: true,
          mfaToken: outcome.mfaToken,
          expiresIn: outcome.expiresIn,
        };
      }
      return { ok: true, tokens: outcome.tokens };
    }
    return { ok: false, failure: toApiFailure(response.status, error) };
  } catch (error) {
    return { ok: false, failure: networkFailure(error) };
  }
}

/**
 * `POST /auth/login/mfa` — другий крок: челендж плюс код.
 *
 * Відповідь тут завжди одна — та сама `TokenPair`, що й у вході без 2FA, тож і
 * тип результату звичайний `LoginResult`: після цього кроку сесія або є, або
 * її немає, третього стану не лишилося.
 *
 * У `code` їде **або** шестизначний код із застосунку, **або** код
 * відновлення. Розрізняє їх бекенд, і клієнту знати різницю не треба: обидва
 * приходять з однієї форми, а нормалізація (пробіли, дефіси, регістр) теж на
 * бекенді. Перекладати одне в інше тут означало б завести другу правду про
 * формат кодів.
 *
 * Куки не пише — як і `login()`. Челендж стирає викликач після успіху.
 */
export async function loginMfa(mfaToken: string, code: string): Promise<LoginResult> {
  try {
    const { data, error, response } = await createApiClient().POST("/auth/login/mfa", {
      body: { mfa_token: mfaToken, code },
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
