/**
 * Розкладка `GET /me` у профіль інтерфейсу — і зокрема полиця.
 *
 * Поля, які ця задача додала (`plan`, `maxActiveWatches`), коштують дорого,
 * якщо їх переплутати: «у вас безкоштовна» замість платної читається людиною
 * як факт про її акаунт, а не як збій, і перевіряти таке лише очима не варто.
 *
 * Тест навмисно перевіряє **не форматування, а відповідність полів**: усі
 * чотири числа беруться зі своїх полів відповіді, і жодне не виводиться з
 * назви полиці. Тлумачити `plan` на клієнті (мовляв, `free` — значить стільки
 * фільтрів) означало б тримати другу копію сітки, яка розійдеться з бекендом
 * мовчки — щойно там поміняють число або комусь виставлять власний ліміт.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { UserRead } from "@/lib/api/types";
import { toAccountProfile } from "@/lib/auth/profile";

/** Відповідь `/me` людини на платній полиці — з числами, які не збігаються між собою. */
const PAID_USER: UserRead = {
  id: 42,
  email: "me@example.com",
  is_active: true,
  is_admin: false,
  role: "user",
  email_verified_at: "2026-08-20T09:41:03.114000Z",
  list_view: "grid",
  plan: "paid",
  max_active_filters: 10,
  max_active_watches: 20,
  min_check_interval_seconds: 180,
  webhook_allowed: true,
  created_at: "2026-08-13T18:24:11.482913Z",
};

const FREE_USER: UserRead = {
  ...PAID_USER,
  plan: "free",
  max_active_filters: 3,
  max_active_watches: 3,
  min_check_interval_seconds: 21_600,
  webhook_allowed: false,
};

describe("toAccountProfile", () => {
  test("прокидає назву полиці як є — це ключ, а не підпис", () => {
    assert.equal(toAccountProfile(PAID_USER).plan, "paid");
    assert.equal(toAccountProfile(FREE_USER).plan, "free");
  });

  test("прокидає ліміт стежень окремо від ліміту фільтрів", () => {
    // На платній це різні числа (10 і 20) саме для того, щоб переплутані поля
    // було видно: збіг на free (3 і 3) сховав би помилку.
    const paid = toAccountProfile(PAID_USER);
    assert.equal(paid.maxActiveWatches, 20);
    assert.equal(paid.maxActiveFilters, 10);
  });

  test("усі чотири межі — зі своїх полів відповіді", () => {
    const free = toAccountProfile(FREE_USER);
    assert.equal(free.maxActiveFilters, 3);
    assert.equal(free.maxActiveWatches, 3);
    assert.equal(free.minCheckIntervalSeconds, 21_600);
    assert.equal(free.webhookAllowed, false);
  });

  test("решта профілю не постраждала", () => {
    const profile = toAccountProfile(PAID_USER);
    assert.equal(profile.email, "me@example.com");
    assert.equal(profile.emailVerifiedAt, "2026-08-20T09:41:03.114000Z");
    assert.equal(profile.listView, "grid");
  });

  test("роль прокидається як є — і не виводиться з `is_admin`", () => {
    // 🔴 Найдорожчий рядок цього тесту — модератор. `is_admin` у нього
    // `false` (поле відповідає на «чи все дозволено»), а роль підвищена, і
    // будь-яка спроба вивести одне з іншого зламала б саме цей випадок —
    // тихо й на користь безпеки в неправильний бік.
    const moderator = toAccountProfile({ ...PAID_USER, role: "moderator" });
    assert.equal(moderator.role, "moderator");
    assert.equal(moderator.plan, "paid", "роль не має чіпати полицю");

    assert.equal(toAccountProfile(PAID_USER).role, "user");
    assert.equal(toAccountProfile({ ...PAID_USER, role: "superadmin" }).role, "superadmin");
  });

  test("непідтверджена пошта — `null`, а не `undefined`", () => {
    const profile = toAccountProfile({ ...PAID_USER, email_verified_at: null });
    assert.equal(profile.emailVerifiedAt, null);
  });
});
