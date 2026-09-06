/**
 * Поріг віку оголошення у формі фільтра.
 *
 * Поле нове й на вигляд просте, але має рівно ті самі три пастки, що й пороги
 * зниження ціни, — і кожна з них мовчазна:
 *
 * 🔴 **Порожнє поле — це `null`, а не нуль.** На бекенді `null` означає «як
 * усюди в сервісі» (`settings.listing_max_age_days`), а нуль там заборонений
 * `CHECK`-ом і 422-кою: він зробив би несвіжим геть усе, включно зі щойно
 * створеним оголошенням, тобто тихо вимкнув би фільтр назавжди. Варто цій
 * ланці перетворити `""` на `0` — і людина побачить наслідок не в формі, а
 * через тиждень тиші.
 *
 * 🔴 **На виході — `number`, а не рядок.** На відміну від порогів ціни
 * (`Decimal`, тому рядком — див. `lib/validation/decimal.ts`), це звичайний
 * `int`, і бекенд чекає число.
 *
 * 🔴 **Межі повторюють бекенд**, щоб людина бачила підказку під полем, а не
 * 422 після «Зберегти»: `> 0` (той самий `CHECK` у `apps/api/app/models/filter.py`)
 * і стеля `MAX_LISTING_MAX_AGE_DAYS` з `apps/api/app/schemas/filter.py`.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  filterFormSchema,
  MAX_LISTING_MAX_AGE_DAYS,
  type FilterFormInput,
} from "@/lib/validation/filter";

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

function errorFor(input: FilterFormInput): string | undefined {
  const parsed = filterFormSchema.safeParse(input);
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === "listing_max_age_days")
    ?.message;
}

describe("порожнє поле = «як усюди в сервісі»", () => {
  test("форма без порога валідна й шле null, а не нуль", () => {
    const parsed = filterFormSchema.safeParse(filterValues());
    assert.ok(parsed.success, "поле необов'язкове");
    assert.equal(parsed.data.listing_max_age_days, null);
  });

  test("пробіли — це теж порожньо", () => {
    const parsed = filterFormSchema.safeParse(filterValues({ listing_max_age_days: "   " }));
    assert.ok(parsed.success);
    assert.equal(parsed.data.listing_max_age_days, null);
  });
});

describe("значення доїжджає числом", () => {
  test("нерухомість і авто: 365 діб — типовий випадок, заради якого поле й існує", () => {
    const parsed = filterFormSchema.safeParse(filterValues({ listing_max_age_days: "365" }));
    assert.ok(parsed.success);
    // Саме число: на бекенді це `int`, а не `Decimal`.
    assert.equal(parsed.data.listing_max_age_days, 365);
    assert.equal(typeof parsed.data.listing_max_age_days, "number");
  });
});

describe("межі повторюють бекенд", () => {
  test("нуль відхиляється: «зняти відсічку» — це порожнє поле або велике число", () => {
    assert.match(errorFor(filterValues({ listing_max_age_days: "0" })) ?? "", /більшим за нуль/);
  });

  test("від'ємне не проходить — мінус це не цифра", () => {
    assert.ok(errorFor(filterValues({ listing_max_age_days: "-5" })));
  });

  test("дробове не проходить: доба — неподільна одиниця цього порога", () => {
    assert.match(errorFor(filterValues({ listing_max_age_days: "1.5" })) ?? "", /цілі числа/);
  });

  test("не число — підказка під полем, а не похід у API", () => {
    assert.ok(errorFor(filterValues({ listing_max_age_days: "багато" })));
  });

  test("рівно стеля — валідне: це і є спосіб зняти відсічку по суті", () => {
    const parsed = filterFormSchema.safeParse(
      filterValues({ listing_max_age_days: String(MAX_LISTING_MAX_AGE_DAYS) }),
    );
    assert.ok(parsed.success);
    assert.equal(parsed.data.listing_max_age_days, MAX_LISTING_MAX_AGE_DAYS);
  });

  test("вище стелі — 422 на бекенді, тож і тут", () => {
    assert.ok(
      errorFor(filterValues({ listing_max_age_days: String(MAX_LISTING_MAX_AGE_DAYS + 1) })),
    );
  });

  test("одна доба — валідна: це найтісніший осмислений поріг", () => {
    const parsed = filterFormSchema.safeParse(filterValues({ listing_max_age_days: "1" }));
    assert.ok(parsed.success);
    assert.equal(parsed.data.listing_max_age_days, 1);
  });
});
