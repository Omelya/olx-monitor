/**
 * Розбір адреси списку користувачів.
 *
 * ⚠️ Усе, що приходить у `searchParams`, — це ввід стороннього, і сторінка
 * мусить пережити будь-яке сміття, показавши повний перелік замість 422 від
 * бекенда. Перевіряється саме це, а не «функція повертає об'єкт».
 *
 * 🔴 Окремо зафіксовано, що **зміна фільтра скидає зсув**: сторінка 5 у новій,
 * вужчій вибірці — це майже завжди порожнеча, і людина вирішить, що фільтр
 * нічого не знайшов, хоч результати є на першій сторінці.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  EMPTY_USERS_QUERY,
  isUsersNarrowed,
  parseUsersQuery,
  toIsActive,
  USERS_PAGE_SIZE,
  usersFilterHref,
  usersHref,
  usersPageHref,
} from "@/lib/admin/users-params";

describe("Розбір адреси переліку користувачів", () => {
  test("порожня адреса дає порожній запит", () => {
    assert.deepEqual(parseUsersQuery({}), EMPTY_USERS_QUERY);
  });

  test("сміття у фільтрах мовчки відкидається, а не валить сторінку", () => {
    const query = parseUsersQuery({
      role: "; drop table users",
      plan: "platinum",
      activity: "maybe",
    });

    assert.equal(query.role, null);
    assert.equal(query.plan, null);
    assert.equal(query.activity, null);
  });

  test("справжні значення проїжджають", () => {
    const query = parseUsersQuery({ role: "moderator", plan: "paid", activity: "blocked" });

    assert.equal(query.role, "moderator");
    assert.equal(query.plan, "paid");
    assert.equal(query.activity, "blocked");
  });

  test("пробіли навколо пошти зрізаються — це наслідок копіювання зі звернення", () => {
    assert.equal(parseUsersQuery({ email: "  user@example.com " }).email, "user@example.com");
  });

  test("кривий зсув округлюється донизу до цілої сторінки", () => {
    // Інакше «далі» з `?offset=7` тасувало б рядки між сторінками: частина
    // акаунтів показалася б двічі, частина — жодного разу.
    assert.equal(parseUsersQuery({ offset: "7" }).offset, 0);
    assert.equal(parseUsersQuery({ offset: String(USERS_PAGE_SIZE + 3) }).offset, USERS_PAGE_SIZE);
    assert.equal(parseUsersQuery({ offset: "-40" }).offset, 0);
    assert.equal(parseUsersQuery({ offset: "багато" }).offset, 0);
  });
});

describe("Складання адреси", () => {
  test("порожній запит дає адресу без параметрів", () => {
    assert.equal(usersHref(EMPTY_USERS_QUERY), "/admin/users");
  });

  test("зміна фільтра скидає зсув", () => {
    const onPageThree = { ...EMPTY_USERS_QUERY, offset: USERS_PAGE_SIZE * 2 };

    // Найтихіша поломка гортання: новий фільтр із чужим зсувом віддає
    // порожню сторінку, і фільтр виглядає як «нічого не знайшов».
    assert.equal(
      usersFilterHref(onPageThree, { role: "moderator" }),
      "/admin/users?role=moderator",
    );
  });

  test("гортання зберігає фільтри", () => {
    const narrowed = { ...EMPTY_USERS_QUERY, role: "moderator" as const, email: "ops" };

    assert.equal(
      usersPageHref(narrowed, USERS_PAGE_SIZE),
      `/admin/users?email=ops&role=moderator&offset=${USERS_PAGE_SIZE}`,
    );
  });

  test("від'ємний зсув затискається до нуля", () => {
    assert.equal(usersPageHref(EMPTY_USERS_QUERY, -20), "/admin/users");
  });

  test("адреса переживає обіг: розібрати те, що склали", () => {
    const query = {
      ...EMPTY_USERS_QUERY,
      email: "ops",
      plan: "free" as const,
      activity: "blocked" as const,
    };
    const href = usersHref(query);
    const params = Object.fromEntries(new URL(href, "https://example.com").searchParams);

    assert.deepEqual(parseUsersQuery(params), query);
  });
});

describe("Порожній стан і фільтр активності", () => {
  test("звуженою вибірка вважається від будь-якого фільтра", () => {
    assert.equal(isUsersNarrowed(EMPTY_USERS_QUERY), false);
    assert.equal(isUsersNarrowed({ ...EMPTY_USERS_QUERY, email: "ops" }), true);
    assert.equal(isUsersNarrowed({ ...EMPTY_USERS_QUERY, activity: "blocked" }), true);
  });

  test("незаданий фільтр активності їде як відсутній, а не як null", () => {
    // `null` у query-параметрі openapi-fetch перетворив би на `is_active=null`
    // у рядку запиту — тобто бекенд отримав би значення замість відсутності.
    assert.equal(toIsActive(null), undefined);
    assert.equal(toIsActive("active"), true);
    assert.equal(toIsActive("blocked"), false);
  });
});
