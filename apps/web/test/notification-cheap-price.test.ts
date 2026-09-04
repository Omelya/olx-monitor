/**
 * Подробиці події «дешевше за типову» — чи не бреше картка про точність.
 *
 * 🔴 **Головне тут — що жоден із цих тестів не пройде, якщо хтось «спростить»
 * подання до одного числа.** Спокуса очевидна: «23 713,74 – 31 622,78 грн»
 * довше й важче читається за «≈ 27 668 грн». Але друге — твердження про
 * точність, якої в даних немає: медіана відома лише з точністю до кошика
 * (`app/services/price_aggregates.py`, `median_from_buckets`). Тому нижче є
 * тест, який ловить саме середину кошика як число.
 *
 * Решта перевірок — про два інші способи збрехати мовчанням: прочерк замість
 * «і вище» і однаковий текст для зрізу по місту й по всій країні.
 *
 * Тести дзеркалять `price-benchmark.test.ts`: подробиці в картці історії й
 * блок на сторінці оголошення показують **один і той самий факт**, тож і
 * ловити їх треба однаково.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { NotificationCheapPrice, SegmentScope } from "@/lib/api/types";
import { cheapPriceText } from "@/lib/notifications/cheap-price";

/** Подія з прикладу в контракті — від неї відхиляємося в кожному тесті. */
function cheap(overrides: Partial<NotificationCheapPrice> = {}): NotificationCheapPrice {
  return {
    price: "18000.00",
    median_low: "23713.74",
    median_high: "31622.78",
    currency: "UAH",
    scope: "city",
    percent: "24.1",
    ...overrides,
  };
}

/** Пробіли в «23 713,74» — нерозривні, тож порівнювати треба без них. */
function plain(value: string): string {
  return value.replace(/\s/g, " ");
}

describe("подробиці події про низьку ціну", () => {
  test("показує ціну самого оголошення — те, що порівнювали", () => {
    const { price } = cheapPriceText(cheap());
    assert.equal(plain(price!), "18 000 грн");
  });

  test("показує, на скільки — готовим числом з події", () => {
    // Відсоток береться з бекенда, а не рахується вдруге з двох чисел:
    // другий підрахунок рано чи пізно розійшовся б із першим на округленні.
    const { discount } = cheapPriceText(cheap());
    assert.match(discount!, /24,1/);
  });

  test("відсоток названо від нижньої межі, а не «від типової»", () => {
    // 🔴 На бекенді це `(median_low - price) / median_low`
    // (`app/services/cheap_price.py`). «−24,1% від типової» приписало б числу
    // точність, якої в ньому немає: від якої саме точки кошика — незрозуміло.
    const { discount } = cheapPriceText(cheap());
    assert.match(discount!, /нижньої межі/);
  });

  test("зайвий нуль у відсотку не друкується", () => {
    const { discount } = cheapPriceText(cheap({ percent: "25.0" }));
    assert.match(discount!, /25%/);
    assert.ok(!discount!.includes("25,0"), "«25,0%» — зайвий нуль");
  });
});

describe("обидві межі кошика — і жодної середини", () => {
  test("у виводі присутні обидва числа", () => {
    const { benchmark } = cheapPriceText(cheap());
    assert.match(plain(benchmark!), /23 713,74/);
    assert.match(plain(benchmark!), /31 622,78/);
  });

  test("середина кошика ніде не рахується", () => {
    // 🔴 Той самий тест, що в `price-benchmark.test.ts`: `(low + high) / 2`
    // виглядало б точніше, ніж дані дозволяють. Це найважливіший рядок файлу —
    // він падає рівно тоді, коли хтось звів дві межі в одне число.
    const { benchmark } = cheapPriceText(cheap({ median_low: "1000", median_high: "2000" }));
    assert.ok(!plain(benchmark!).includes("1 500"), "порахована середина кошика");
  });

  test("спроба показати одне число замість двох меж падає", () => {
    // Обидві межі мусять бути присутні **кожна окремо**: подання, зведене до
    // однієї цифри, не може задовольнити обидва порівняння одночасно.
    const { benchmark } = cheapPriceText(cheap({ median_low: "10000", median_high: "20000" }));
    const text = plain(benchmark!);
    assert.match(text, /10 000/);
    assert.match(text, /20 000/);
  });

  test("валюта ставиться один раз, у кінці діапазону", () => {
    const { benchmark } = cheapPriceText(cheap());
    assert.equal(plain(benchmark!).match(/грн/g)?.length, 1);
  });

  test("валюти не зводяться — друкується та, що в події", () => {
    const { benchmark, price } = cheapPriceText(cheap({ currency: "USD" }));
    assert.match(plain(benchmark!), /\$/);
    assert.match(plain(price!), /\$/);
  });
});

describe("median_high: null — це «і вище», а не «даних немає»", () => {
  const { benchmark } = cheapPriceText(cheap({ median_high: null }));

  test("каже «і вище»", () => {
    // 🔴 Останній кошик шкали просто не має стелі. Стану «даних немає» в цій
    // події не буває взагалі: подія без даних не створюється
    // (`app/services/cheap_price.py`).
    assert.match(benchmark!, /і вище/);
  });

  test("не каже про брак даних і не малює прочерку", () => {
    assert.ok(!benchmark!.includes("—"), "прочерк читався б як дірка в даних");
    assert.ok(!/замало|немає даних|невідомо/.test(benchmark!), "це не «даних немає»");
  });

  test("нижня межа все одно названа повністю", () => {
    assert.match(plain(benchmark!), /23 713,74/);
  });
});

describe("зріз — обов'язкова частина твердження", () => {
  const SCOPES: SegmentScope[] = ["city", "region", "country"];

  test("присутній у поданні для кожного зрізу", () => {
    for (const scope of SCOPES) {
      const { benchmark } = cheapPriceText(cheap({ scope }));
      assert.ok(benchmark!.length > 0, `порожнє подання для ${scope}`);
    }
  });

  test("місто, область і країна звучать по-різному", () => {
    // ⚠️ «Дешевше за типову в цьому місті» і «по всій Україні» — твердження
    // різної ваги. Надрукувати їх однаково означало б ввести людину в оману.
    const texts = SCOPES.map((scope) => cheapPriceText(cheap({ scope })).benchmark);
    assert.equal(new Set(texts).size, SCOPES.length);
  });

  test("країна названа країною, місто — містом", () => {
    assert.match(cheapPriceText(cheap({ scope: "country" })).benchmark!, /Україні/);
    assert.match(cheapPriceText(cheap({ scope: "city" })).benchmark!, /місті/);
    assert.match(cheapPriceText(cheap({ scope: "region" })).benchmark!, /області/);
  });

  test("зріз стоїть у самому реченні, а не окремим полем", () => {
    // Подання свідомо не має окремого поля під зріз: винесений убік, він
    // читався б як примітка, а не як частина твердження. Тому і межі, і зріз
    // мусять знайтися в одному рядку.
    const text = plain(cheapPriceText(cheap()).benchmark!);
    assert.match(text, /23 713,74/);
    assert.match(text, /місті/);
    assert.ok(text.indexOf("місті") > text.indexOf("23 713,74"), "зріз — після діапазону");
  });
});

describe("зіпсовані числа не друкуються порожнечею", () => {
  test("нечислова межа знімає діапазон, а не малює «NaN»", () => {
    const { benchmark } = cheapPriceText(cheap({ median_low: "" }));
    assert.equal(benchmark, null);
  });

  test("нечисловий відсоток знімає значок, а не малює «NaN»", () => {
    const { discount } = cheapPriceText(cheap({ percent: "" }));
    assert.equal(discount, null);
  });
});
