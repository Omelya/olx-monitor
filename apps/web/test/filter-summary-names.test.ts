/**
 * Назви замість ідентифікаторів у стислому описі фільтра.
 *
 * Перевіряється сам мапінг — чиста функція, без React і без мережі. Правил
 * два, і обидва ламаються тихо:
 *
 * 1. **Назва є в довіднику — показуємо назву.** Інакше картка каже `#1602`
 *    там, де людина очікує «Квартири».
 * 2. **Назви немає — показуємо `#id`, а не порожнє й не помилку.** Довідник
 *    має право не приїхати (503, порожній кеш, немає снімка), і це наскрізний
 *    принцип проєкту, а не окремий випадок цієї картки.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { FilterParams } from "@/lib/api/types";
import {
  cityLookupRegions,
  districtLookupCities,
  locationLabel,
  numericParam,
  toNameMap,
  type LocationNames,
} from "@/lib/filters/locations";
import { summarizeParams } from "@/lib/filters/params";

/** Довідники, як їх збирає `filterLocationNames` на сторінці списку. */
const NAMES: LocationNames = {
  categories: toNameMap([{ id: 1602, name: "Квартири" }]),
  regions: toNameMap([{ id: 25, name: "Київська область" }]),
  cities: toNameMap([{ id: 268, name: "Київ" }]),
  districts: toNameMap([{ id: 1, name: "Голосіївський" }]),
};

/** Стан «жоден довідник не приїхав» — те, що має деградувати до `#id`. */
const NO_NAMES: LocationNames = {
  categories: new Map(),
  regions: new Map(),
  cities: new Map(),
  districts: new Map(),
};

const KYIV_FLAT = {
  category_id: 1602,
  region_id: 25,
  city_id: 268,
  district_id: 1,
} as FilterParams;

/** Значення ярлика за підписом — так само, як його читає людина на картці. */
function valueOf(items: readonly { label: string; value: string }[], label: string) {
  return items.find((item) => item.label === label)?.value;
}

describe("summarizeParams: назви гео й категорії", () => {
  test("довідник є — показуються назви, а не ідентифікатори", () => {
    const summary = summarizeParams(KYIV_FLAT, {}, NAMES);

    assert.equal(valueOf(summary, "категорія"), "Квартири");
    assert.equal(valueOf(summary, "регіон"), "Київська область");
    assert.equal(valueOf(summary, "місто"), "Київ");
    assert.equal(valueOf(summary, "район"), "Голосіївський");
  });

  test("довідника немає — лишається #id, а не порожнє й не помилка", () => {
    const summary = summarizeParams(KYIV_FLAT, {}, NO_NAMES);

    assert.equal(valueOf(summary, "категорія"), "#1602");
    assert.equal(valueOf(summary, "регіон"), "#25");
    assert.equal(valueOf(summary, "місто"), "#268");
    assert.equal(valueOf(summary, "район"), "#1");
  });

  test("довідники не передані взагалі — та сама деградація до #id", () => {
    // Дефолт параметра — теж робочий шлях: картку рендерять і без назв
    // (`locationNames` необов'язковий), і мовчати вона там не має права.
    const summary = summarizeParams(KYIV_FLAT);

    assert.equal(valueOf(summary, "категорія"), "#1602");
    assert.equal(valueOf(summary, "район"), "#1");
  });

  test("частковий довідник: відоме — назвою, невідоме — ідентифікатором", () => {
    // Найчастіший реальний стан: категорії й області приїхали (вони є в
    // снімку), а міста — ні, бо їхнього снімка немає навмисно.
    const summary = summarizeParams(KYIV_FLAT, {}, { ...NAMES, cities: new Map() });

    assert.equal(valueOf(summary, "категорія"), "Квартири");
    assert.equal(valueOf(summary, "місто"), "#268");
  });

  test("незаданих гео-параметрів у зведенні немає взагалі", () => {
    const summary = summarizeParams({ query: "ноутбук" } as FilterParams, {}, NAMES);

    assert.equal(valueOf(summary, "категорія"), undefined);
    assert.equal(valueOf(summary, "місто"), undefined);
    assert.equal(valueOf(summary, "район"), undefined);
    assert.equal(valueOf(summary, "запит"), "ноутбук");
  });

  test("район показується й без області — за самим містом", () => {
    // Район адресується містом, а не областю, тож відсутній `region_id` на
    // нього не впливає: це різні довідники.
    const summary = summarizeParams({ city_id: 268, district_id: 1 } as FilterParams, {}, NAMES);

    assert.equal(valueOf(summary, "район"), "Голосіївський");
    assert.equal(valueOf(summary, "регіон"), undefined);
  });
});

describe("locationLabel", () => {
  test("немає ідентифікатора — немає й ярлика", () => {
    assert.equal(locationLabel(undefined, NAMES.regions), undefined);
  });

  test("нуль — це ідентифікатор, а не «порожньо»", () => {
    // `params.region_id ? …` відкидав би 0 мовчки. Валідного нуля в OLX
    // немає, але правило «показуємо все, що задано» не має винятків за
    // значенням: інакше зникнення ярлика виглядало б як відсутність фільтра.
    assert.equal(locationLabel(0, new Map()), "#0");
  });
});

describe("toNameMap", () => {
  test("дублікат id не перетирає першу назву", () => {
    const names = toNameMap([
      { id: 268, name: "Київ" },
      { id: 268, name: "Київ (дубль)" },
    ]);

    assert.equal(names.get(268), "Київ");
  });

  test("порожній довідник — порожня мапа, а не виняток", () => {
    assert.equal(toNameMap([]).size, 0);
  });
});

describe("numericParam", () => {
  test("рядок замість числа не стає ярликом", () => {
    // Параметри могли прийти з ручного виклику API; рядок тут — не число, і
    // вигадувати за нього назву ми не будемо.
    assert.equal(numericParam({ city_id: "268" } as unknown as FilterParams, "city_id"), undefined);
  });

  test("параметрів немає — undefined, а не падіння", () => {
    assert.equal(numericParam(undefined, "category_id"), undefined);
  });
});

describe("групування запитів за довідниками", () => {
  const filters = [
    { params: { region_id: 25, city_id: 268 } as FilterParams },
    { params: { region_id: 25, city_id: 60 } as FilterParams },
    { params: { region_id: 5, city_id: 176, district_id: 12 } as FilterParams },
  ];

  test("міста питаються по одному разу на область, а не на фільтр", () => {
    assert.deepEqual(
      cityLookupRegions(filters).toSorted((a, b) => a - b),
      [5, 25],
    );
  });

  test("фільтр без області в запити за містами не потрапляє", () => {
    // Місто без області назви не отримає (довідник міст параметризований
    // областю) — і питати заради нього нема кого.
    assert.deepEqual(cityLookupRegions([{ params: { city_id: 268 } as FilterParams }]), []);
  });

  test("райони питаються лише для міст, у яких район справді заданий", () => {
    assert.deepEqual(districtLookupCities(filters), [176]);
  });
});
