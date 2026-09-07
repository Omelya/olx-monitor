/**
 * Куки з токенами і робота з їхнім строком життя.
 *
 * Токени лежать у **httpOnly**-куках, а не в `localStorage`: до localStorage
 * дістається будь-який XSS, до httpOnly-куки — ні. Наслідок: JS у браузері
 * токена не бачить взагалі, тому всі запити до бекенду робить серверна частина
 * Next.js (Route Handler-и, Server Actions, RSC).
 *
 * Модуль свідомо без `server-only` і без `next/headers`: його імпортує ще й
 * middleware, який виконується в edge-рантаймі.
 */

export const ACCESS_TOKEN_COOKIE = "olx_access_token";
export const REFRESH_TOKEN_COOKIE = "olx_refresh_token";

/**
 * Кука челендж-токена другого кроку входу.
 *
 * 🔴 **Окрема кука, а не та сама, що в access-токена, і це головне рішення
 * другого кроку.** Челендж — це недороблена сесія: він доводить лише те, що
 * пароль зійшовся, і в `Authorization: Bearer` не працює ніде (див.
 * `MfaChallenge` у бекенді). Але воротар (`middleware.ts`) вирішує, чи людина
 * ввійшла, за `isTokenUsable(ACCESS_TOKEN_COOKIE)` — а той перевіряє **лише
 * підпис і строк**. Челендж-токен обидві перевірки проходить. Поклади його в
 * ту саму куку — і воротар пустив би людину в застосунок, не спитавши код,
 * тобто другий фактор перестав би існувати саме тоді, коли він увімкнений.
 *
 * Ім'я тому й інше: жодна перевірка сесії цієї куки не читає взагалі, і
 * зробити це випадково неможливо — треба назвати константу явно.
 *
 * **Чому кука, а не приховане поле форми.** Токен так само не потрапляє в JS
 * (`httpOnly`), його не видно в DOM і не лишається в історії браузера, а
 * екран коду переживає перезавантаження сторінки — на відміну від поля, яке
 * після F5 зникло б разом із можливістю доввійти.
 */
export const MFA_CHALLENGE_COOKIE = "olx_mfa_challenge";

/**
 * За скільки секунд до `exp` вважаємо access-токен уже протухлим.
 * Запас на дорогу до бекенду і на розбіжність годинників.
 */
const EXPIRY_SKEW_SECONDS = 30;

/** Скільки живе refresh-кука, якщо `exp` у токені прочитати не вдалося (30 днів). */
const REFRESH_COOKIE_FALLBACK_MAX_AGE = 30 * 24 * 60 * 60;

export interface CookieOptions {
  httpOnly: true;
  sameSite: "lax";
  secure: boolean;
  path: string;
  maxAge: number;
}

function cookieOptions(maxAge: number): CookieOptions {
  return {
    httpOnly: true,
    // `lax`, а не `strict`: інакше після переходу за зовнішнім посиланням
    // користувач бачив би себе розлогіненим. CSRF це не відкриває — усі
    // змінювальні запити йдуть через POST з тіла same-origin.
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge,
  };
}

/** Payload JWT — нам із нього потрібен лише `exp`. */
interface JwtPayload {
  exp?: number;
}

/**
 * `exp` із JWT, **без перевірки підпису**.
 *
 * Підпис тут і не потрібен: значення використовується тільки щоб вирішити
 * «чи варто йти по новий токен». Єдиний, хто вирішує, чи токен справжній, —
 * бекенд. Зіпсована кука в найгіршому разі призведе до зайвого 401.
 */
export function readTokenExpiry(token: string): number | null {
  const payload = token.split(".")[1];
  if (!payload) {
    return null;
  }
  try {
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const parsed = JSON.parse(json) as JwtPayload;
    return typeof parsed.exp === "number" ? parsed.exp : null;
  } catch {
    return null;
  }
}

/** Чи токен ще придатний (із запасом `EXPIRY_SKEW_SECONDS`). */
export function isTokenUsable(token: string | undefined): token is string {
  if (!token) {
    return false;
  }
  const exp = readTokenExpiry(token);
  // Токен без читабельного `exp` вважаємо придатним: хай бекенд віддасть 401,
  // якщо він насправді зіпсований.
  if (exp === null) {
    return true;
  }
  return exp - EXPIRY_SKEW_SECONDS > Date.now() / 1000;
}

export interface TokenCookie {
  name: string;
  value: string;
  options: CookieOptions;
}

/**
 * Пара токенів із `/auth/login` → дві куки, готові до запису.
 *
 * `maxAge` access-куки береться з `expires_in`, refresh-куки — з її власного
 * `exp`: бекенд TTL refresh-токена в тілі відповіді не повертає.
 */
export function tokenCookies(tokens: {
  access_token: string;
  refresh_token: string;
  expires_in: number;
}): [TokenCookie, TokenCookie] {
  const refreshExp = readTokenExpiry(tokens.refresh_token);
  const refreshMaxAge =
    refreshExp === null
      ? REFRESH_COOKIE_FALLBACK_MAX_AGE
      : Math.max(0, Math.round(refreshExp - Date.now() / 1000));

  return [
    {
      name: ACCESS_TOKEN_COOKIE,
      value: tokens.access_token,
      options: cookieOptions(tokens.expires_in),
    },
    {
      name: REFRESH_TOKEN_COOKIE,
      value: tokens.refresh_token,
      options: cookieOptions(refreshMaxAge),
    },
  ];
}

/** Ті самі дві куки, але порожні й із нульовим часом життя — щоб браузер їх стер. */
export function clearedTokenCookies(): [TokenCookie, TokenCookie] {
  return [
    { name: ACCESS_TOKEN_COOKIE, value: "", options: cookieOptions(0) },
    { name: REFRESH_TOKEN_COOKIE, value: "", options: cookieOptions(0) },
  ];
}

/**
 * Кука з челендж-токеном другого кроку.
 *
 * `maxAge` — рівно `expires_in` від бекенда, тобто кука вмирає разом із самим
 * токеном. Пережити його вона не має права: протухлий челендж у браузері
 * означав би екран уведення коду, який гарантовано відповість 401, і людина
 * не зрозуміла б, чому правильний код не приймається.
 */
export function mfaChallengeCookie(token: string, expiresIn: number): TokenCookie {
  return {
    name: MFA_CHALLENGE_COOKIE,
    value: token,
    options: cookieOptions(Math.max(0, expiresIn)),
  };
}

/** Порожня кука челенджа — щоб браузер стер її після вдалого (чи кинутого) входу. */
export function clearedMfaChallengeCookie(): TokenCookie {
  return { name: MFA_CHALLENGE_COOKIE, value: "", options: cookieOptions(0) };
}
