/**
 * Радіус пошуку (`distance`) на боці форми: ярлик у зведенні і мапінг у `params`.
 *
 * Три правила, і кожне ламається тихо — тобто без падіння, з фільтром, який
 * шукає не те, що просила людина:
 *
 * 1. **Радіус видно в картці.** Це задане звуження, і мовчати про нього не
 *    можна так само, як про місто чи район (`summarizeParams`).
 * 2. **`0` ≡ «без радіуса» — ключ прибирається, а не зберігається нулем.**
 *    У OLX це одне й те саме (`docs/olx-api/README.md`, §3.6.2: `vtc` при `0`
 *    дорівнює `vtc` без параметра), і та сама доктрина вже описана для
 *    `filter_bool_*`: «без фільтра» — це **відсутність ключа**.
 * 3. **Радіус іде разом із містом.** OLX відхиляє `distance` без `city_id`
 *    400-кою (§3.6.3), тож очищене місто мусить забирати радіус із собою —
 *    інакше збереження давало б 422 на рівному місці.
 *
 * Перелік `DISTANCE_OPTIONS` навмисно **не** перевіряється як контракт: API OLX
 * приймає будь-яке ціле ≥ 0, і фільтр із `distance=20`, створений через API,
 * має лишатись читабельним.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { FilterParams } from "@/lib/api/types";
import { formFieldsToParams, paramsToFormFields, summarizeParams } from "@/lib/filters/params";
import type { FilterFormValues } from "@/lib/validation/filter";

/** Значення ярлика за підписом — так само, як його читає людина на картці. */
function valueOf(items: readonly { label: string; value: string }[], label: string) {
  return items.find((item) => item.label === label)?.value;
}

/** Значення форми «за замовчуванням» — щоб у кожному тесті було видно тільки суть. */
function formValues(overrides: Partial<FilterFormValues> = {}): FilterFormValues {
  return {
    name: "Фільтр",
    query: "",
    // Виключні слова в `params` не потрапляють ніколи — це наш фільтр, а не
    // параметр OLX, — тож тут вони просто мовчазний порожній список.
    exclude_words: [],
    category_id: null,
    region_id: null,
    city_id: null,
    district_id: null,
    distance: null,
    price_from: null,
    price_to: null,
    // Пороги зниження ціни — теж не параметр OLX: у `params` вони не їдуть.
    price_drop_min_percent: null,
    price_drop_min_amount: null,
    listing_max_age_days: null,
    currency: "",
    state: [],
    owner_type: "",
    check_interval_seconds: 300,
    is_active: true,
    extras: {},
    ...overrides,
  };
}

describe("summarizeParams: ярлик радіуса", () => {
  test("радіус показується окремим ярликом", () => {
    const summary = summarizeParams({ city_id: 268, distance: 30 } as FilterParams);

    assert.equal(valueOf(summary, "радіус"), "+30 км");
  });

  test("радіуса немає — немає й ярлика", () => {
    const summary = summarizeParams({ city_id: 268 } as FilterParams);

    assert.equal(valueOf(summary, "радіус"), undefined);
  });

  test("нуль з ручного виклику API ярликом не стає", () => {
    // `0` — це «тільки моє місто», тобто рівно те, що вже сказав ярлик міста.
    // Форма нуль і не зберігає, але в `params` з API він трапитись може.
    const summary = summarizeParams({ city_id: 268, distance: 0 } as FilterParams);

    assert.equal(valueOf(summary, "радіус"), undefined);
    assert.equal(valueOf(summary, "місто"), "#268");
  });

  test("значення поза переліком форми показується як є", () => {
    // API OLX приймає будь-яке ціле; перелік у формі — зручність, не контракт.
    const summary = summarizeParams({ city_id: 268, distance: 20 } as FilterParams);

    assert.equal(valueOf(summary, "радіус"), "+20 км");
  });
});

describe("formFieldsToParams: радіус", () => {
  test("обраний радіус їде в params числом", () => {
    const params = formFieldsToParams(formValues({ city_id: 268, distance: 30 }));

    assert.equal(params.distance, 30);
  });

  test("«тільки моє місто» (0) прибирає ключ, а не зберігає нуль", () => {
    const params = formFieldsToParams(formValues({ city_id: 268, distance: 0 }), {
      city_id: 268,
      distance: 30,
    } as FilterParams);

    assert.equal("distance" in params, false);
  });

  test("очищене місто забирає радіус із собою", () => {
    // Те саме правило, що вже діє для району: інакше збереження дало б 422.
    const params = formFieldsToParams(formValues({ query: "iphone", distance: 30 }), {
      city_id: 268,
      distance: 30,
    } as FilterParams);

    assert.equal("distance" in params, false);
    assert.equal("city_id" in params, false);
  });

  test("радіус не значиться серед «параметрів, яких немає у формі»", () => {
    // Ключ, якого немає в `EDITABLE_PARAM_KEYS`, потрапив би у примітку
    // «збережеться без змін» — тобто форма казала б, що не редагує те, що
    // редагує.
    const params = formFieldsToParams(formValues({ city_id: 268, distance: 50 }), {
      city_id: 268,
      sort_by: "created_at:desc",
    } as FilterParams);

    assert.equal(params.distance, 50);
    assert.equal(params.sort_by, "created_at:desc");
  });
});

describe("paramsToFormFields: радіус", () => {
  test("збережений радіус повертається в поле рядком", () => {
    const fields = paramsToFormFields({ city_id: 268, distance: 30 } as FilterParams);

    assert.equal(fields.distance, "30");
  });

  test("радіуса немає — поле порожнє, а не «0»", () => {
    const fields = paramsToFormFields({ city_id: 268 } as FilterParams);

    assert.equal(fields.distance, "");
  });
});
