/**
 * Валюта обов'язкова, щойно задано межу ціни.
 *
 * Це закриття follow-up'а задачі #1057 — і, що важливіше, другого боку однієї
 * двозначності:
 *
 * 🔴 До #1057 «будь-яка валюта» означала «порівнюй із однією, яку виберемо ми»,
 * і межа «до 60 000» без валюти відсівала 69 карток AUTO.RIA із 70 — це й була
 * скарга «не отримав жодного оголошення».
 *
 * 🔴 Полагодження зробило «будь-яку» справді будь-якою: підходить, якщо картка
 * вкладається хоч в одній із валют, у яких вона сама себе оцінила. Тим самим
 * воно відкрило дзеркальну помилку — «до 60 000» без валюти тепер пропускає й
 * 57 000 $, і 57 000 €. У коді відсіву це не лікується: там нема з чого
 * дізнатися, яку валюту людина мала на увазі. Тому питаємо у формі.
 *
 * 🔴 **Без меж валюта лишається необов'язковою.** Фільтр «усі квартири в
 * Києві» без цін — законний, і вимагати від нього валюту було б вимогою
 * заповнити поле, яке ні на що не впливає.
 *
 * ⚠️ Правило живе **лише у формі**: `apps/api/app/schemas/filter.py` суворішим
 * не стає, інакше вже збережені фільтри без валюти перестали б читатись, а API
 * закрився б для того, що раніше приймав.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { filterFormSchema, type FilterFormInput } from "@/lib/validation/filter";

function filterValues(overrides: Partial<FilterFormInput> = {}): FilterFormInput {
  return {
    name: "Квартира в Києві",
    query: "квартира",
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

/** Повідомлення, що впало саме на поле `currency`, — або `undefined`. */
function currencyError(overrides: Partial<FilterFormInput>): string | undefined {
  const parsed = filterFormSchema.safeParse(filterValues(overrides));
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path[0] === "currency")?.message;
}

describe("валюта разом із межею ціни", () => {
  test("межа «до» без валюти — помилка на полі валюти", () => {
    const message = currencyError({ price_to: "60000" });
    assert.ok(message, "очікували помилку: «до 60 000» без валюти двозначне");
    assert.match(message, /валюту/);
  });

  test("межа «від» без валюти — так само помилка", () => {
    assert.ok(currencyError({ price_from: "5000" }));
  });

  test("обидві межі без валюти — помилка", () => {
    assert.ok(currencyError({ price_from: "5000", price_to: "60000" }));
  });

  test("межа з валютою проходить", () => {
    assert.equal(
      currencyError({ price_from: "5000", price_to: "60000", currency: "USD" }),
      undefined,
    );
  });

  test("одна межа з валютою проходить", () => {
    assert.equal(currencyError({ price_to: "60000", currency: "UAH" }), undefined);
  });

  test("без меж і без валюти — чисто: це законний фільтр за категорією", () => {
    assert.equal(currencyError({ query: "", category_id: "1037" }), undefined);
  });

  test("нульова межа — це теж межа, а не «не задано»", () => {
    // `optionalPrice` перетворює `""` на `null`, але `"0"` — на `0`, і воно
    // проходить у `params`. Тож валюта потрібна й тут, інакше «від 0» лишиться
    // тією самою двозначною межею.
    assert.ok(currencyError({ price_from: "0" }));
  });

  test("порожня валюта разом із межею не ламає решту полів", () => {
    // Сторожовий тест: нова перевірка мусить додавати рівно одну проблему, а не
    // валити парсинг цілком і ховати підказки під іншими полями.
    const parsed = filterFormSchema.safeParse(filterValues({ price_to: "60000" }));
    assert.equal(parsed.success, false);
    assert.deepEqual(
      parsed.error.issues.map((issue) => issue.path.join(".")),
      ["currency"],
    );
  });
});
