/**
 * Рік в абсолютній даті — задача №911.
 *
 * Симптом, який тут закривається: `dateTimeFormatter` у `lib/format.ts`
 * складався з `day`/`month`/`hour`/`minute` без `year`, тож картка оголошення
 * показувала «7 серп., 18:51» і для цьогорічного оголошення, і для торішнього.
 * У стрічці, де поруч лежать обидва, відрізнити їх було неможливо взагалі.
 *
 * 🔴 Перевіряється саме **пара**: рік з'являється для чужого року і НЕ
 * з'являється для поточного. Тест лише на першу половину проходив би й на
 * тупому «завжди дописуємо рік», а це інша поведінка — вона засмічує стрічку,
 * де майже все цьогорічне.
 *
 * `now` передається параметром, а не підміняється годинник: формат прибитий до
 * `Europe/Kyiv` (див. коментар у `lib/format.ts`), тож при фіксованому `now`
 * результат детермінований у будь-якому поясі, де це ганяють.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { formatDateTime, formatDateTimeFull, formatRelativeTime } from "../src/lib/format";

/** 11 вересня 2026, 12:00 UTC — «зараз» для всіх перевірок нижче. */
const NOW = Date.parse("2026-09-11T12:00:00Z");

describe("formatDateTime", () => {
  test("рік не дописується для дати з поточного року", () => {
    const label = formatDateTime("2026-08-02T15:51:00Z", NOW);
    assert.ok(!label.includes("2026"), `рік зайвий у «${label}»`);
    assert.ok(label.includes("серп"), `місяць загубився у «${label}»`);
  });

  test("рік дописується для торішньої дати", () => {
    const label = formatDateTime("2025-08-07T15:51:00Z", NOW);
    assert.ok(label.includes("2025"), `рік не показано у «${label}»`);
  });

  test("31 грудня і 1 січня — різні роки, хоч різниця в добу", () => {
    // 18:00 UTC = 20:00 у Києві, тобто ще певно 31 грудня 2025.
    const newYearsDay = Date.parse("2026-01-01T09:00:00Z");
    assert.ok(formatDateTime("2025-12-31T18:00:00Z", newYearsDay).includes("2025"));
    assert.ok(!formatDateTime("2026-01-01T08:00:00Z", newYearsDay).includes("2026"));
  });

  test("рік рахується в поясі сервісу, а не в поясі середовища", () => {
    // 31 грудня 22:00 UTC — це вже 1 січня 00:00 у Києві, тобто той самий рік,
    // що й `now`. `getFullYear()` на UTC-сервері дав би тут зайвий «2025».
    const now = Date.parse("2026-06-01T12:00:00Z");
    const label = formatDateTime("2025-12-31T22:00:00Z", now);
    assert.ok(!label.includes("2025"), `пояс не врахований: «${label}»`);
  });

  test("сміття замість дати — прочерк, а не «Invalid Date»", () => {
    assert.equal(formatDateTime("не дата", NOW), "—");
    assert.equal(formatDateTimeFull("не дата"), "—");
  });
});

describe("formatDateTimeFull", () => {
  test("рік є завжди, навіть для поточного року", () => {
    assert.ok(formatDateTimeFull("2026-08-02T15:51:00Z").includes("2026"));
    assert.ok(formatDateTimeFull("2025-08-07T15:51:00Z").includes("2025"));
  });
});

describe("formatRelativeTime", () => {
  test("відносна мітка ближче тижня роком не обростає", () => {
    assert.equal(formatRelativeTime("2026-09-08T12:00:00Z", NOW), "3 дні тому");
  });

  test("понад тиждень — абсолютна дата, і рік у ній підкоряється тому ж правилу", () => {
    assert.ok(!formatRelativeTime("2026-08-02T15:51:00Z", NOW).includes("2026"));
    assert.ok(formatRelativeTime("2025-08-07T15:51:00Z", NOW).includes("2025"));
  });
});
