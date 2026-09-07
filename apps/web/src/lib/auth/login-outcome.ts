import type { MfaChallenge, TokenPair } from "@/lib/api/types";

/**
 * Розбір **тіла** відповіді `POST /auth/login` у два різні виходи.
 *
 * Модуль **чистий** навмисно — без `server-only` і без мережі, — щоб розбір
 * перевірявся через `node --test` (`apps/web/test/`). Сам похід у API живе в
 * `./session.ts` поруч, і звідти ж це реекспортується. Причина розділення та
 * сама, що в `./profile.ts`: ціна помилки тут неспівмірна з розміром коду.
 *
 * 🔴 **Що саме коштує дорого.** Бекенд відповідає розрізнюваним об'єднанням:
 * `mfa_required: false` — пара токенів, `mfa_required: true` — лише
 * короткоживучий челендж. Переплутати гілки означає покласти челендж-токен
 * туди, де застосунок чекає access, — а челендж проходить перевірку воротаря
 * (підпис і строк у нього справжні), тобто другий фактор мовчки перестав би
 * існувати саме для тих, хто його увімкнув. Це не та помилка, яку видно очима
 * на екрані: усе працює, просто нікого ні про що не питають.
 */

/** Тіло успішної відповіді логіна — одна з двох форм. */
export type LoginBody = TokenPair | MfaChallenge;

/**
 * Що робити далі: класти сесію чи вести на другий крок.
 *
 * `kind` — власне поле, а не прокинутий `mfa_required`: воно читається як
 * рішення («сесія» / «челендж»), а не як ознака відповіді, і саме рішення
 * перевіряють тести.
 */
export type LoginBodyOutcome =
  | { kind: "session"; tokens: TokenPair }
  | { kind: "challenge"; mfaToken: string; expiresIn: number };

/**
 * Тіло відповіді → рішення.
 *
 * Звуження за літеральним полем — те, заради чого контракт зроблено
 * об'єднанням: доти, доки `mfa_required` не перевірено, у TypeScript немає ні
 * `access_token`, ні `mfa_token`. Тобто гілку неможливо переплутати мовчки —
 * помилка стає помилкою збірки.
 */
export function toLoginOutcome(body: LoginBody): LoginBodyOutcome {
  if (body.mfa_required) {
    return { kind: "challenge", mfaToken: body.mfa_token, expiresIn: body.expires_in };
  }
  return { kind: "session", tokens: body };
}
