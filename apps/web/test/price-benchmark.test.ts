/**
 * Бенчмарк ціни: чи не бреше рядок там, де сервіс сказав правду.
 *
 * 🔴 **Головне тут — що жоден із цих тестів не пройде, якщо хтось порахує
 * середину кошика.** Контракт (`apps/api/app/schemas/price_benchmark.py`)
 * віддає медіану двома межами навмисно: у сховищі гістограма, і медіана
 * відома з точністю до кошика. `(low + high) / 2` виглядало б точніше, ніж
 * дані дозволяють, — тому нижче є тест, який ловить саме це число.
 *
 * Решта перевірок — про три способи збрехати мовчанням: показати нуль
 * замість «не знаю», прочерк замість «і вище» і однаковий текст для зрізу по
 * місту й по всій країні.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { PriceBenchmarkRead, SegmentScope } from "@/lib/api/types";
import {
  benchmarkText,
  formatBenchmarkBasis,
  formatBenchmarkRange,
  hasComparablePrice,
} from "@/lib/listings/benchmark";

/** Відповідь із прикладу в контракті — від неї відхиляємося в кожному тесті. */
function benchmark(overrides: Partial<PriceBenchmarkRead> = {}): PriceBenchmarkRead {
  return {
    verdict: "below",
    price: "18000.00",
    currency: "UAH",
    median_low: 23713.74,
    median_high: 31622.78,
    listings: 214,
    scope: "city",
    window_days: 30,
    ...overrides,
  };
}

/** Пробіли в «24 000» — нерозривні, тож порівнювати треба без них. */
function plain(value: string): string {
  return value.replace(/\s/g, " ");
}

describe("діапазон типової ціни", () => {
  test("малюється двома межами, а не однією цифрою", () => {
    const range = plain(formatBenchmarkRange(23713.74, 31622.78, "UAH")!);
    assert.match(range, /23 713,74/);
    assert.match(range, /31 622,78/);
    assert.match(range, /грн/);
  });

  test("🔴 середина кошика не рахується ніде", () => {
    // Якби хтось замінив дві межі одним «приблизно 27 668», цей тест упав би —
    // і це єдина причина, чому він написаний саме числом.
    const middle = (23713.74 + 31622.78) / 2;
    const range = plain(formatBenchmarkRange(23713.74, 31622.78, "UAH")!);
    assert.doesNotMatch(range, new RegExp(String(Math.round(middle))));
    assert.doesNotMatch(range, /27 668/);

    const text = benchmarkText(benchmark());
    assert.doesNotMatch(plain(text.range!), /27 668/);
  });

  test("median_high === null — «і вище», а не прочерк", () => {
    const range = plain(formatBenchmarkRange(50000, null, "UAH")!);
    assert.match(range, /від 50 000 грн і вище/);
    // Прочерк тут читався б як «даних немає», хоча дані є: просто в
    // останнього кошика шкали немає стелі.
    assert.doesNotMatch(range, /—|–|-/);
  });

  test("знак валюти ставиться один раз, у кінці", () => {
    const range = plain(formatBenchmarkRange(1000, 2000, "UAH")!);
    assert.equal(range.match(/грн/g)?.length, 1);
    assert.match(range, /грн$/);
  });

  test("валюта не перераховується — береться та, що прийшла", () => {
    assert.match(plain(formatBenchmarkRange(100, 200, "USD")!), /\$$/);
    assert.match(plain(formatBenchmarkRange(100, 200, "EUR")!), /€$/);
  });

  test("без нижньої межі діапазону немає взагалі", () => {
    assert.equal(formatBenchmarkRange(null, null, "UAH"), null);
    assert.equal(formatBenchmarkRange(undefined, 200, "UAH"), null);
  });
});

describe("вердикт у тексті", () => {
  test("below і above читаються по-різному й обидва — не «в межах»", () => {
    const below = benchmarkText(benchmark({ verdict: "below" }));
    const above = benchmarkText(benchmark({ verdict: "above" }));
    const within = benchmarkText(benchmark({ verdict: "within" }));

    assert.match(below.headline, /Дешевше/);
    assert.match(above.headline, /Дорожче/);
    assert.match(within.headline, /в межах/);
    assert.notEqual(below.headline, above.headline);
  });

  test("тон збігається з вердиктом — блок не фарбується навмання", () => {
    assert.equal(benchmarkText(benchmark({ verdict: "below" })).tone, "below");
    assert.equal(benchmarkText(benchmark({ verdict: "above" })).tone, "above");
    assert.equal(benchmarkText(benchmark({ verdict: "within" })).tone, "within");
  });

  test("діапазон і підпора є при кожному відомому вердикті", () => {
    for (const verdict of ["below", "within", "above"] as const) {
      const text = benchmarkText(benchmark({ verdict }));
      assert.notEqual(text.range, null, verdict);
      assert.notEqual(text.basis, null, verdict);
    }
  });
});

describe("unknown — названа відповідь, а не порожнеча", () => {
  const unknown = benchmarkText(
    benchmark({
      verdict: "unknown",
      median_low: null,
      median_high: null,
      listings: 0,
      scope: null,
    }),
  );

  test("каже «нема з чим порівняти», а не показує нуль", () => {
    assert.match(unknown.headline, /Порівняти нема з чим/);
    // 🔴 Нуль тут був би числом, тобто твердженням про ринок, якого сервіс
    // не робив.
    assert.doesNotMatch(unknown.headline, /0/);
    assert.notEqual(unknown.headline, "");
  });

  test("чисел немає взагалі — ні діапазону, ні «за 0 оголошеннями»", () => {
    assert.equal(unknown.range, null);
    assert.equal(unknown.basis, null);
    assert.equal(unknown.tone, "unknown");
  });

  test("відповідь без меж зводиться до unknown, навіть якщо вердикт інший", () => {
    // Контракт такого не обіцяє, але намалювати діапазон із `null` однаково
    // нічим — краще чесне «не знаю», ніж порожні межі.
    const broken = benchmarkText(benchmark({ verdict: "below", median_low: null }));
    assert.equal(broken.tone, "unknown");
    assert.equal(broken.range, null);
  });
});

describe("зріз (scope) видно в тексті", () => {
  const phrases = (["city", "region", "country"] as const).map(
    (scope: SegmentScope) => benchmarkText(benchmark({ scope })).range!,
  );

  test("місто, область і країна сформульовані по-різному", () => {
    // ⚠️ «Типова ціна в цьому місті» і «типова ціна по всій Україні» — різні
    // за вагою твердження. Однаковий текст був би введенням в оману.
    assert.equal(new Set(phrases).size, 3);
  });

  test("кожен зріз названий словами, а не кодом", () => {
    const [city, region, country] = phrases;
    assert.match(city!, /в цьому місті/);
    assert.match(region!, /в цій області/);
    assert.match(country!, /по всій Україні/);
    for (const phrase of phrases) {
      assert.doesNotMatch(phrase!, /city|region|country/);
    }
  });
});

describe("чим підкріплене твердження", () => {
  test("число оголошень і вікно друкуються повністю", () => {
    assert.equal(formatBenchmarkBasis(214, 30), "за 214 оголошеннями за 30 днів");
  });

  test("відмінки не ламаються на одиниці", () => {
    assert.equal(formatBenchmarkBasis(1, 1), "за 1 оголошенням за 1 день");
    assert.equal(formatBenchmarkBasis(2, 3), "за 2 оголошеннями за 3 дні");
    assert.equal(formatBenchmarkBasis(11, 11), "за 11 оголошеннями за 11 днів");
  });

  test("31 і 214 оголошень видно як різні числа", () => {
    // Якщо число сховати, відповідь по 31 і по 214 виглядає однаково, хоч
    // важить по-різному.
    assert.notEqual(formatBenchmarkBasis(31, 30), formatBenchmarkBasis(214, 30));
  });
});

describe("договірна ціна", () => {
  test("порівнювати нема чого, коли ціни немає", () => {
    assert.equal(hasComparablePrice(benchmark({ price: null })), false);
    assert.equal(hasComparablePrice(benchmark({ price: "18000.00" })), true);
  });

  test("діапазон від ціни оголошення не залежить", () => {
    const text = benchmarkText(benchmark({ price: null, verdict: "within" }));
    assert.notEqual(text.range, null);
  });
});
