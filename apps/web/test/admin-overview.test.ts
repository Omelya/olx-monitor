/**
 * Розбір відповіді `GET /admin/overview` — і головне, що в ньому є: `null` ≠ `0`.
 *
 * Бекенд віддає **200 із `null`** у частині полів, коли Redis не відповів, і
 * робить це свідомо: екран навантаження дивляться саме тоді, коли щось уже
 * зламалося, тож віддати частину даних корисніше, ніж 500. Ціна цього рішення
 * лягає на клієнта — будь-який `?? 0` дорогою перетворює «не знаємо» на
 * «нуль», а це протилежні висновки: за нулем вільних слотів ідуть гасити
 * пожежу, за невідомістю — піднімати Redis. Тест фіксує саме це перетворення,
 * а не форматування.
 *
 * Друга перевірка — вікно: бекенд **підтягує** значення поза діапазоном до
 * межі замість помилки, тож екран мусить показувати пораховане вікно, а не
 * запитане.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  NO_POLLS_IN_WINDOW,
  REDIS_UNAVAILABLE,
  parseWindowHours,
  toOverviewView,
} from "@/lib/admin/overview";
import type { AdminOverviewRead } from "@/lib/api/types";

/** Повна відповідь: усе зібралося, Redis живий, походи були. */
const FULL: AdminOverviewRead = {
  window_hours: 24,
  window_start: "2026-09-06T09:00:00Z",
  window_end: "2026-09-07T09:00:00Z",
  polling: {
    total: 1200,
    ok: 1100,
    failed: 40,
    skipped: 30,
    locked: 20,
    busy: 10,
    skipped_backoff: 12,
    success_rate: 0.9166,
    requests: 1500,
    blocked: 7,
    retries: 33,
    duration_p50_ms: 812,
    duration_p95_ms: 3140,
  },
  health: {
    state: "ok",
    verdict: "good",
    checked_at: "2026-09-07T08:55:00Z",
    changed_at: "2026-09-05T12:00:00Z",
    window_minutes: 30,
    total: 90,
    ok: 88,
    success_rate: 0.9777,
    consecutive_bad: 0,
    consecutive_good: 14,
  },
  health_stale: false,
  olx: {
    slots_total: 8,
    slots_busy: 3,
    slots_free: 5,
    active_polls: 4,
    filters_backed_off: 2,
  },
  queue: { filters_due: 17, filters_active: 4000, watches_due: 5 },
};

/**
 * Часткова відповідь: Redis мовчить, походів за вікно не було.
 *
 * Обидві діри тут одночасно навмисно — вони різного походження, і причини в
 * них мають бути різні, попри однаковий вигляд на екрані.
 */
const PARTIAL: AdminOverviewRead = {
  ...FULL,
  polling: {
    ...FULL.polling,
    total: 0,
    ok: 0,
    failed: 0,
    skipped: 0,
    locked: 0,
    busy: 0,
    skipped_backoff: 0,
    success_rate: null,
    requests: 0,
    blocked: 0,
    retries: 0,
    duration_p50_ms: null,
    duration_p95_ms: null,
  },
  health: null,
  health_stale: null,
  olx: {
    // `slots_total` з конфіга, а не з Redis: воно відоме навіть коли решта ні.
    slots_total: 8,
    slots_busy: null,
    slots_free: null,
    active_polls: null,
    filters_backed_off: null,
  },
};

describe("Розбір знімка навантаження", () => {
  test("повна відповідь розкладається по своїх полях", () => {
    const view = toOverviewView(FULL);

    assert.equal(view.windowHours, 24);
    assert.deepEqual(view.polling.successRate, { known: true, value: 0.9166 });
    assert.deepEqual(view.polling.durationP95Ms, { known: true, value: 3140 });
    assert.deepEqual(view.olx.slotsFree, { known: true, value: 5 });
    assert.equal(view.olx.slotsTotal, 8);
    assert.equal(view.queue.filtersDue, 17);
    assert.equal(view.health?.windowMinutes, 30);
    assert.equal(view.healthStale, false);
  });

  test("недоступний Redis дає «невідомо», а не нулі", () => {
    const view = toOverviewView(PARTIAL);

    // Головне твердження всього файлу. Якби тут стояв `?? 0`, обидва
    // assert'и нижче пройшли б із `{ known: true, value: 0 }` — і екран
    // показав би «вільних слотів немає» замість «не знаємо, скільки їх».
    assert.equal(view.olx.slotsFree.known, false);
    assert.equal(view.olx.slotsBusy.known, false);
    assert.equal(view.olx.activePolls.known, false);
    assert.equal(view.olx.filtersBackedOff.known, false);

    assert.notDeepEqual(view.olx.slotsFree, { known: true, value: 0 });
  });

  test("нуль лишається нулем — його ні з чим не плутають", () => {
    // Зворотний бік попереднього тесту: перетворення не має «на всяк випадок»
    // вважати невідомим і чесний нуль. Порожня база віддає саме нулі, і вони
    // означають рівно те, що написано.
    const view = toOverviewView(PARTIAL);

    assert.deepEqual(view.polling.total, 0);
    assert.deepEqual(view.polling.blocked, 0);
    assert.deepEqual(view.queue.filtersDue, 17);
  });

  test("причина невідомості розрізняє мертвий Redis і порожнє вікно", () => {
    const view = toOverviewView(PARTIAL);

    // Виглядають однаково («невідомо»), але діагнози протилежні: у першому
    // випадку піднімають Redis, у другому — не роблять нічого, бо це просто
    // тиха доба. Тому причина їде разом зі значенням.
    assert.equal(
      view.olx.slotsFree.known === false ? view.olx.slotsFree.reason : null,
      REDIS_UNAVAILABLE,
    );
    assert.equal(
      view.polling.successRate.known === false ? view.polling.successRate.reason : null,
      NO_POLLS_IN_WINDOW,
    );
  });

  test("відсутній вердикт сторожа — не помилка й не «все погано»", () => {
    const view = toOverviewView(PARTIAL);

    // `null` тут означає «висновку немає»: свіжий стенд або мертвий Redis.
    // Показати замість цього «просідання» було б хибною тривогою.
    assert.equal(view.health, null);
    assert.equal(view.healthStale, null);
  });

  test("вікно береться з відповіді, а не з запиту", () => {
    // Бекенд підтягує значення поза діапазоном до межі, тож повернуте вікно
    // може не збігатися з надісланим — підпис має називати пораховане.
    const clamped = toOverviewView({ ...FULL, window_hours: 168 });
    assert.equal(clamped.windowHours, 168);
  });
});

describe("Розбір ?window_hours=", () => {
  test("звичні значення проходять як є", () => {
    assert.equal(parseWindowHours("1"), 1);
    assert.equal(parseWindowHours("24"), 24);
    assert.equal(parseWindowHours("168"), 168);
  });

  test("сміття й порожнеча дають добу, а не помилку", () => {
    // Зіпсований параметр в адресі — не привід не показати екран, по якому
    // діагностують сервіс.
    assert.equal(parseWindowHours(undefined), 24);
    assert.equal(parseWindowHours(""), 24);
    assert.equal(parseWindowHours("хтозна"), 24);
  });

  test("значення поза діапазоном затискається до межі", () => {
    assert.equal(parseWindowHours("0"), 1);
    assert.equal(parseWindowHours("-5"), 1);
    assert.equal(parseWindowHours("100000"), 168);
  });

  test("дубльований параметр бере перше значення", () => {
    // `?window_hours=1&window_hours=24` приходить масивом — екран має
    // показатися, а не впасти на несподіваній формі параметра.
    assert.equal(parseWindowHours(["1", "24"]), 1);
  });
});
