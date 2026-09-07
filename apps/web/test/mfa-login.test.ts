/**
 * Другий крок входу: розбір двох форм відповіді логіна й куки, у які це лягає.
 *
 * 🔴 **Найдорожчий тест файлу — `test("челендж не лягає в куку access-токена")`.**
 * Челендж-токен — це недороблена сесія: він доводить лише те, що пароль
 * зійшовся. Але воротар (`middleware.ts`) вирішує, чи людина ввійшла, за
 * `isTokenUsable(ACCESS_TOKEN_COOKIE)`, а той перевіряє **тільки підпис і
 * строк** — обидві перевірки челендж проходить чесно. Поклади його в ту саму
 * куку, і застосунок пустив би людину всередину, не спитавши код: другий
 * фактор перестав би існувати рівно для тих, хто його увімкнув, і на екрані
 * це виглядало б як успішний вхід. Помилка, якої не видно очима, — тому вона
 * пінеться тестом.
 *
 * Друге за ціною — розбір самої відповіді (`toLoginOutcome`). Гілки там
 * розведені літеральним полем, тобто переплутати їх мовчки не дає вже
 * TypeScript; тест тримає те, чого тип не тримає, — що з кожної гілки
 * дістаються **саме ті** поля.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { MfaChallenge, TokenPair } from "@/lib/api/types";
import { toLoginOutcome } from "@/lib/auth/login-outcome";
import {
  ACCESS_TOKEN_COOKIE,
  MFA_CHALLENGE_COOKIE,
  REFRESH_TOKEN_COOKIE,
  clearedMfaChallengeCookie,
  isTokenUsable,
  mfaChallengeCookie,
  tokenCookies,
} from "@/lib/auth/tokens";

/** JWT із заданим `exp` — підпис несправжній, бо його тут ніхто не перевіряє. */
function jwt(expSeconds: number): string {
  const payload = Buffer.from(JSON.stringify({ exp: expSeconds }))
    .toString("base64")
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  return `header.${payload}.signature`;
}

const inAnHour = Math.floor(Date.now() / 1000) + 3600;

const TOKENS: TokenPair = {
  mfa_required: false,
  access_token: jwt(inAnHour),
  refresh_token: jwt(inAnHour * 2),
  token_type: "bearer",
  expires_in: 900,
};

const CHALLENGE: MfaChallenge = {
  mfa_required: true,
  mfa_token: jwt(Math.floor(Date.now() / 1000) + 300),
  expires_in: 300,
};

describe("toLoginOutcome", () => {
  test("пара токенів — це сесія, і з неї беруться саме токени", () => {
    const outcome = toLoginOutcome(TOKENS);
    assert.equal(outcome.kind, "session");
    assert.equal(outcome.kind === "session" && outcome.tokens.access_token, TOKENS.access_token);
  });

  test("челендж — це не сесія, і токенів у ньому немає", () => {
    const outcome = toLoginOutcome(CHALLENGE);
    assert.equal(outcome.kind, "challenge");
    assert.equal(outcome.kind === "challenge" && outcome.mfaToken, CHALLENGE.mfa_token);
    // Строк життя їде разом із токеном: саме він задає `maxAge` куки, і кука
    // не має права пережити токен.
    assert.equal(outcome.kind === "challenge" && outcome.expiresIn, 300);
    assert.ok(!("tokens" in outcome), "у гілці челенджа не має бути токенів");
  });

  test("гілка визначається ознакою, а не наявністю полів", () => {
    // Найтихіша з можливих помилок — вибір гілки за `"access_token" in body`.
    // Бекенд обіцяє саме ознаку, і саме її ми читаємо: тіло з ознакою
    // «челендж» лишається челенджем, що б у ньому ще не лежало.
    const outcome = toLoginOutcome({ ...CHALLENGE } as MfaChallenge);
    assert.equal(outcome.kind, "challenge");
  });
});

describe("куки другого кроку", () => {
  test("🔴 челендж не лягає в куку access-токена", () => {
    const challenge = mfaChallengeCookie(CHALLENGE.mfa_token, CHALLENGE.expires_in);

    // Головне твердження файлу: ім'я куки інше, ніж у сесійних.
    assert.notEqual(challenge.name, ACCESS_TOKEN_COOKIE);
    assert.notEqual(challenge.name, REFRESH_TOKEN_COOKIE);
    assert.equal(challenge.name, MFA_CHALLENGE_COOKIE);

    // І навпаки: сесійні куки не містять челенджа. Перевіряємо саме значення,
    // а не лише імена, — переплутати можна й при правильних іменах.
    const [access, refresh] = tokenCookies(TOKENS);
    assert.equal(access.name, ACCESS_TOKEN_COOKIE);
    assert.notEqual(access.value, CHALLENGE.mfa_token);
    assert.notEqual(refresh.value, CHALLENGE.mfa_token);
  });

  test("челендж виглядає придатним для воротаря — тому й потрібна окрема кука", () => {
    // Це те саме твердження, тільки з іншого боку: `isTokenUsable` (яким
    // воротар вирішує, чи людина ввійшла) не бачить у челенджі нічого
    // підозрілого. Саме тому розділяти доводиться кукою, а не перевіркою
    // токена — перевірити тут нічого.
    assert.equal(isTokenUsable(CHALLENGE.mfa_token), true);
  });

  test("кука челенджа httpOnly і живе рівно стільки, скільки токен", () => {
    const cookie = mfaChallengeCookie(CHALLENGE.mfa_token, 300);
    assert.equal(cookie.options.maxAge, 300);
    // httpOnly — щоб JS у браузері не дістався до токена так само, як не
    // дістається до access.
    assert.equal(cookie.options.httpOnly, true);
    assert.equal(cookie.options.path, "/");
  });

  test("протермінований челендж не оживає від'ємним maxAge", () => {
    // `expires_in` міг доїхати від'ємним (годинники розійшлися, відповідь
    // затрималася). Від'ємний `maxAge` браузер трактує як «сесійна кука»,
    // тобто така, що живе до закриття вкладки, — тобто ДОВШЕ за токен.
    assert.equal(mfaChallengeCookie(CHALLENGE.mfa_token, -5).options.maxAge, 0);
  });

  test("стерта кука челенджа порожня й з нульовим часом життя", () => {
    const cleared = clearedMfaChallengeCookie();
    assert.equal(cleared.name, MFA_CHALLENGE_COOKIE);
    assert.equal(cleared.value, "");
    assert.equal(cleared.options.maxAge, 0);
  });
});
