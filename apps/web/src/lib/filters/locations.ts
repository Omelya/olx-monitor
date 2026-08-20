import type { FilterParams } from "@/lib/api/types";

/**
 * Назви категорії, області, міста й району для стислого опису фільтра.
 *
 * У `params` лежать самі ідентифікатори OLX (`category_id: 1602`), бо саме їх
 * розуміє OLX і саме їх зберігає бекенд. Показувати `#1602` людині — те саме,
 * що не показувати нічого, тому список фільтрів підтягує довідники й передає
 * сюди готову мапу id → назва.
 *
 * ⚠️ **Тільки з сервера.** Довідники OLX із браузера недосяжні (CORS + WAF
 * CloudFront, `docs/olx-api/README.md` §2.1), тож збирання мапи живе в RSC —
 * так само, як `categoryFilterLabels`.
 *
 * **Fail-open — головне правило цього модуля.** Довідник має право не приїхати
 * (503, порожній кеш, немає снімка), і це не аварія: назви просто не буде, а
 * ярлик деградує до `#id`. Ніде нижче немає гілки, яка ламала б рендер чи
 * лишала порожнє значення замість ідентифікатора.
 */

/** Мапа id → назва для одного довідника (категорії, області, міста, райони). */
export type NameMap = ReadonlyMap<number, string>;

/**
 * Назви всіх чотирьох гео-довідників для одного рендеру сторінки.
 *
 * Мапи окремі, а не одна спільна: ідентифікатори OLX унікальні лише всередині
 * свого довідника (місто 25 і область 25 — різні місця), тож злиття в один
 * словник дало б тихо чужу назву.
 */
export interface LocationNames {
  categories: NameMap;
  regions: NameMap;
  cities: NameMap;
  districts: NameMap;
}

/** Порожні назви — стан «довідників немає»; усе зведеться до `#id`. */
export const EMPTY_LOCATION_NAMES: LocationNames = {
  categories: new Map(),
  regions: new Map(),
  cities: new Map(),
  districts: new Map(),
};

/** `{id, name}[]` → мапа id → назва. Дублікати id розв'язуються на користь першого. */
export function toNameMap(items: readonly { id: number; name: string }[]): NameMap {
  const names = new Map<number, string>();
  for (const item of items) {
    if (!names.has(item.id)) {
      names.set(item.id, item.name);
    }
  }
  return names;
}

/** Числовий параметр фільтра або `undefined`, якщо його немає (чи він не число). */
export function numericParam(
  params: FilterParams | undefined,
  key: "category_id" | "region_id" | "city_id" | "district_id" | "distance",
): number | undefined {
  const value = params?.[key];
  return typeof value === "number" ? value : undefined;
}

/**
 * Назва за ідентифікатором, а якщо її немає — `#id`.
 *
 * Це і є fail-open у одному рядку: `#id` гірший за назву, але незрівнянно
 * кращий за порожній ярлик — людина хоча б бачить, що звуження задане, і може
 * звірити ідентифікатор з URL OLX.
 */
export function locationLabel(id: number | undefined, names: NameMap): string | undefined {
  if (id === undefined) {
    return undefined;
  }
  return names.get(id) ?? `#${id}`;
}

/**
 * Області, міста яких треба спитати, — по одному запиту на **область**, а не
 * на фільтр.
 *
 * Міський довідник параметризований областю, тож фільтри з однієї області
 * діляться одним запитом. Фільтри без `region_id` сюди не потрапляють узагалі
 * — за самим `city_id` місто дістати нізвідки (див. `resolveCityRegions`).
 */
export function cityLookupRegions(filters: readonly { params: FilterParams }[]): number[] {
  const regions = new Set<number>();
  for (const filter of filters) {
    const regionId = numericParam(filter.params, "region_id");
    if (regionId !== undefined && numericParam(filter.params, "city_id") !== undefined) {
      regions.add(regionId);
    }
  }
  return [...regions];
}

/**
 * Міста, райони яких треба спитати.
 *
 * Район адресується містом, і `city_id` у фільтрі з районом є завжди — бекенд
 * відхиляє район без міста (`formFieldsToParams`). Тобто на відміну від міст
 * тут «безбатченків» не буває.
 */
export function districtLookupCities(filters: readonly { params: FilterParams }[]): number[] {
  const cities = new Set<number>();
  for (const filter of filters) {
    const cityId = numericParam(filter.params, "city_id");
    if (cityId !== undefined && numericParam(filter.params, "district_id") !== undefined) {
      cities.add(cityId);
    }
  }
  return [...cities];
}
