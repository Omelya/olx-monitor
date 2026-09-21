/**
 * `"/"` у `PUBLIC_ROUTES` відкриває корінь — і **тільки** корінь.
 *
 * 🔴 Тест існує рівно через те, що помилка тут не видно очима, а коштує всього
 * застосунку. Воротар звіряє маршрути `matches()`-ем, який приймає ще й
 * префікс (`/login` накриває `/login/mfa`), — і якби цей префікс рахувався для
 * `"/"`, то публічним став би **кожен** шлях: `/filters`, `/settings`,
 * `/admin`. Тобто один символ у переліку мовчки вимкнув би авторизацію
 * цілком, і жоден зі звичайних тестів цього не помітив би — сторінки ж
 * відкриваються.
 *
 * Насправді цього не стається: у `matches()` префікс — це «маршрут + скісна»,
 * тож для `"/"` він вироджується в `startsWith("//")`, якого не буває в
 * жодному справжньому шляху. Твердження закріплене тут, бо воно неочевидне:
 * саме на ньому вже спіткнулися двічі під час цієї задачі, прочитавши
 * `startsWith(route)` замість `startsWith(route + "/")`.
 *
 * `matches()` не експортується з `middleware.ts` (там edge-рантайм і купа
 * імпортів, яких у `node --test` немає), тому його поведінка відтворена тут
 * рядок у рядок. Розійтися копії не мають: якщо в middleware зміниться
 * правило звіряння, цей тест треба міняти разом із ним — і саме тоді
 * твердження про `"/"` варто перевірити заново.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { FILTERS_ROUTE, LANDING_ROUTE, PUBLIC_ROUTES, SETTINGS_ROUTE } from "@/lib/routes";

/** Копія `matches()` з `middleware.ts` — див. докстрінг файлу. */
function matches(pathname: string, routes: readonly string[]): boolean {
  return routes.some((route) => pathname === route || pathname.startsWith(`${route}/`));
}

describe("PUBLIC_ROUTES і корінь сайту", () => {
  test("лендінг публічний", () => {
    assert.ok(matches(LANDING_ROUTE, PUBLIC_ROUTES));
  });

  test("захищені маршрути публічними не стають", () => {
    for (const route of [FILTERS_ROUTE, SETTINGS_ROUTE, "/admin", "/filters/12/listings"]) {
      assert.equal(
        matches(route, PUBLIC_ROUTES),
        false,
        `${route} не має бути публічним: воротар перестав би його стерегти`,
      );
    }
  });

  test("корінь не накриває вкладені шляхи власним префіксом", () => {
    // Те саме твердження, але вже без решти переліку: навіть якщо в
    // `PUBLIC_ROUTES` не лишиться нічого, крім `"/"`, застосунок має
    // лишитися закритим.
    assert.equal(matches(FILTERS_ROUTE, [LANDING_ROUTE]), false);
    assert.equal(matches(LANDING_ROUTE, [LANDING_ROUTE]), true);
  });
});
