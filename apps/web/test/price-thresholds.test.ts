/**
 * Пороги ціни у формах: цільова ціна стеження і два пороги фільтра.
 *
 * Три поля, одна схема (`lib/validation/decimal.ts`) і одне правило, заради
 * якого цей файл існує взагалі:
 *
 * 🔴 **Порожнє поле — це `null`, а не нуль і не «0».** На бекенді `null` означає
 * «як було»: для фільтра — дефолт сервісу (5 % / 500 ₴), для стеження — «порога
 * немає». Варто цій ланці перетворити порожній рядок на `0`, і форма мовчки
 * перевела б обидві налаштовні речі в стан, якого користувач не просив: фільтр
 * почав би слати кожну зміну ціни, а стеження — навпаки, замовкло б назавжди.
 * Помилка при цьому не видима ніде, крім поведінки за тиждень.
 *
 * Решта перевірок — межі, які повторюють бекенд (`gt=0`, два знаки після коми,
 * стеля `numeric`), щоб людина бачила підказку під полем, а не 422 після
 * відправки.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { formatDecimal } from "@/lib/validation/decimal";
import {
  filterFormSchema,
  MAX_PRICE_DROP_MIN_PERCENT,
  type FilterFormInput,
} from "@/lib/validation/filter";
import { hasIdleTargetPrice, watchFormSchema, type WatchFormInput } from "@/lib/validation/watch";

function filterValues(overrides: Partial<FilterFormInput> = {}): FilterFormInput {
  return {
    name: "iPhone 15",
    query: "iphone 15",
    exclude_words: "",
    category_id: "",
    region_id: "",
    city_id: "",
    district_id: "",
    distance: "",
    price_from: "",
    price_to: "",
    price_drop_min_percent: "",
    price_drop_min_amount: "",
    listing_max_age_days: "",
    currency: "",
    state: [],
    owner_type: "",
    check_interval_seconds: "300",
    is_active: true,
    extras: {},
    ...overrides,
  };
}

function watchValues(overrides: Partial<WatchFormInput> = {}): WatchFormInput {
  return {
    url: "https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html",
    check_interval_seconds: "3600",
    notify_price: true,
    notify_content: true,
    notify_removed: true,
    target_price: "",
    ...overrides,
  };
}

function filterErrorFor(input: FilterFormInput, path: string): string | undefined {
  const parsed = filterFormSchema.safeParse(input);
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === path)?.message;
}

function watchErrorFor(input: WatchFormInput, path: string): string | undefined {
  const parsed = watchFormSchema.safeParse(input);
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === path)?.message;
}

describe("порожнє поле не змінює дефолтів", () => {
  test("фільтр без порогів шле null, а не нуль", () => {
    const parsed = filterFormSchema.safeParse(filterValues());
    assert.ok(parsed.success, "форма без порогів має бути валідною");
    assert.equal(parsed.data.price_drop_min_percent, null);
    assert.equal(parsed.data.price_drop_min_amount, null);
  });

  test("стеження без цільової ціни шле null, а не нуль", () => {
    const parsed = watchFormSchema.safeParse(watchValues());
    assert.ok(parsed.success, "форма без порога має бути валідною");
    assert.equal(parsed.data.target_price, null);
  });

  test("пробіли — це теж порожньо", () => {
    const parsed = watchFormSchema.safeParse(watchValues({ target_price: "   " }));
    assert.ok(parsed.success);
    assert.equal(parsed.data.target_price, null);
  });
});

describe("значення доїжджає рядком, без арифметики", () => {
  test("десятковий дріб не перетворюється на number", () => {
    const parsed = filterFormSchema.safeParse(filterValues({ price_drop_min_percent: "10.15" }));
    assert.ok(parsed.success);
    // Саме рядок: на бекенді це `Decimal`, і прохід через подвійну точність
    // додав би похибку рівно там, де вирішується доля сповіщення.
    assert.equal(parsed.data.price_drop_min_percent, "10.15");
  });

  test("кома нормалізується в крапку — на цифровому блоці це та сама клавіша", () => {
    const parsed = watchFormSchema.safeParse(watchValues({ target_price: "19999,50" }));
    assert.ok(parsed.success);
    assert.equal(parsed.data.target_price, "19999.50");
  });
});

describe("межі повторюють бекенд", () => {
  test("нуль відхиляється: «вимкнути поріг» — це порожнє поле", () => {
    assert.match(
      filterErrorFor(filterValues({ price_drop_min_percent: "0" }), "price_drop_min_percent") ?? "",
      /більшим за нуль/,
    );
  });

  test("три знаки після коми — 422 на бекенді, тож і тут", () => {
    assert.match(
      watchErrorFor(watchValues({ target_price: "20000.123" }), "target_price") ?? "",
      /двох знаків/,
    );
  });

  test("відсоток більший за 100 не має сенсу", () => {
    assert.ok(
      filterErrorFor(
        filterValues({ price_drop_min_percent: String(MAX_PRICE_DROP_MIN_PERCENT + 1) }),
        "price_drop_min_percent",
      ),
    );
  });

  test("рівно 100 % — валідне: «подешевшало до нуля» теж падіння", () => {
    const parsed = filterFormSchema.safeParse(
      filterValues({ price_drop_min_percent: String(MAX_PRICE_DROP_MIN_PERCENT) }),
    );
    assert.ok(parsed.success);
  });

  test("не число — підказка під полем, а не похід у API", () => {
    assert.ok(watchErrorFor(watchValues({ target_price: "дешево" }), "target_price"));
  });
});

describe("formatDecimal: значення з API → вміст поля", () => {
  test("хвостові нулі зрізаються — людина вписала «10», хай «10» і бачить", () => {
    assert.equal(formatDecimal("10.00"), "10");
  });

  test("значущий знак лишається", () => {
    assert.equal(formatDecimal("0.10"), "0.1");
  });

  test("ціле без коми не чіпається — нулі всередині числа не хвостові", () => {
    assert.equal(formatDecimal("1000"), "1000");
    assert.equal(formatDecimal("1000.00"), "1000");
  });

  test("null і undefined — порожнє поле, тобто «не задано»", () => {
    assert.equal(formatDecimal(null), "");
    assert.equal(formatDecimal(undefined), "");
  });

  test("те, що показала форма, схема приймає назад без змін", () => {
    const parsed = watchFormSchema.safeParse(
      watchValues({ target_price: formatDecimal("20000.00") }),
    );
    assert.ok(parsed.success);
    assert.equal(parsed.data.target_price, "20000");
  });
});

describe("поріг без прапорця ціни — марне налаштування, але не помилка", () => {
  test("форма лишається валідною", () => {
    const parsed = watchFormSchema.safeParse(
      watchValues({ notify_price: false, target_price: "20000" }),
    );
    assert.ok(parsed.success, "стеження з порогом і без прапорця ціни цілком валідне");
  });

  test("але про це є що сказати", () => {
    assert.equal(hasIdleTargetPrice({ notify_price: false, target_price: "20000" }), true);
    assert.equal(hasIdleTargetPrice({ notify_price: true, target_price: "20000" }), false);
    assert.equal(hasIdleTargetPrice({ notify_price: false, target_price: "" }), false);
  });
});
