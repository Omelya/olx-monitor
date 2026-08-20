import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { FilterListingPage, FilterRead } from "@/lib/api/types";

import { toCategoryFilterLabels, type CategoryFilterLabels } from "./category-params";
import { LISTINGS_PAGE_SIZE } from "./listings-contract";
import {
  cityLookupRegions,
  districtLookupCities,
  numericParam,
  toNameMap,
  type LocationNames,
} from "./locations";

/** Читання фільтрів для рендеру сторінок. Мутації — в `actions.ts`. */

export function listFilters(): Promise<ApiResult<FilterRead[]>> {
  return apiQuery((client) => client.GET("/filters"));
}

export function getFilter(filterId: number): Promise<ApiResult<FilterRead>> {
  return apiQuery((client) =>
    client.GET("/filters/{filter_id}", { params: { path: { filter_id: filterId } } }),
  );
}

/**
 * Перша порція стрічки фільтра — для серверного рендеру сторінки.
 *
 * Тільки перша: наступні браузер бере з власного Route Handler-а
 * (`app/api/filters/[id]/listings/route.ts`), бо ходити в API напряму він не
 * може — токен лежить у httpOnly-куці.
 *
 * Курсор сюди не передається навмисно. Стрічка починається згори завжди: у
 * URL його немає, «назад» повертає людину на початок, і жодного стану, який
 * треба було б відновлювати з адреси, тут немає.
 */
export function listFilterListings(filterId: number): Promise<ApiResult<FilterListingPage>> {
  return apiQuery((client) =>
    client.GET("/filters/{filter_id}/listings", {
      params: { path: { filter_id: filterId }, query: { limit: LISTINGS_PAGE_SIZE } },
    }),
  );
}

/**
 * Скільки категорій питаємо заради підписів у списку. Людина тримає одиниці
 * фільтрів, і категорій у них зазвичай одна-дві; межа тут — щоб список із
 * сотнею різних категорій не перетворився на сотню запитів.
 */
const MAX_LABEL_LOOKUPS = 6;

/**
 * Українські назви категорійних фільтрів для списку фільтрів.
 *
 * Довідник потрібен саме тут, бо `params` зберігають сирі імена OLX
 * (`filter_float_total_area`), а показувати їх людині — те саме, що не
 * показувати нічого. Запити дешеві: опис категорії лежить у Redis на бекенді, і
 * той самий запис щойно віддавала форма.
 *
 * Недоступний довідник — не помилка сторінки: без нього ярлики просто
 * підпишуться сирими іменами (`summarizeParams` це вміє).
 *
 * ⚠️ Лейбли з різних категорій зливаються в один словник. Ім'я фільтра в OLX
 * глобальне, тож розбіжність можлива хіба що у **значеннях** сестринських
 * категорій (моделі BMW проти моделей Ford) — і там ціна помилки — чужий
 * підпис на ярлику, а не втрачені дані.
 */
export async function categoryFilterLabels(
  categoryIds: readonly number[],
): Promise<CategoryFilterLabels> {
  const unique = [...new Set(categoryIds)].slice(0, MAX_LABEL_LOOKUPS);
  if (unique.length === 0) {
    return {};
  }

  const results = await Promise.all(
    unique.map((categoryId) =>
      apiQuery((client) =>
        client.GET("/dictionaries/categories/{category_id}/filters", {
          params: { path: { category_id: categoryId } },
        }),
      ),
    ),
  );

  const labels: CategoryFilterLabels = {};
  for (const result of results) {
    if (result.ok) {
      Object.assign(labels, toCategoryFilterLabels(result.data.items));
    }
  }
  return labels;
}

/**
 * Скільки областей і міст питаємо заради назв гео у списку.
 *
 * Межа та сама за духом, що й `MAX_LABEL_LOOKUPS`: фільтрів у людини одиниці,
 * і областей у них зазвичай одна-дві. Обмеження тут — щоб список із сотнею
 * різних областей не перетворився на сотню запитів; що не влізло, деградує до
 * `#id`, як і будь-який недоступний довідник.
 */
const MAX_GEO_LOOKUPS = 6;

/**
 * Назви категорії, області, міста й району для списку фільтрів.
 *
 * Мапи будуються **один раз на рендер сторінки** і передаються в картки
 * готовими. Це принципово для категорій: дерево — 2202 вузли (3.3 МБ HTML на
 * холодному кеші бекенду), і питати його на кожну картку означало б платити за
 * нього стільки разів, скільки в людини фільтрів.
 *
 * ⚠️ **Місто показується назвою лише тоді, коли у фільтра є `region_id`.**
 * Довідник міст параметризований областю (`/dictionaries/regions/{id}/cities`),
 * а точкового «дай місто за id» в OLX немає — і додати його на бекенді без
 * повного довідника міст неможливо: снімка на 29 798 записів у репозиторії
 * немає навмисно (`app/olx/snapshots.py`), а обхід усіх 25 областей заради
 * одного імені — 25 запитів у чужий продакшн на кожен рендер списку. Тому
 * місто без області лишається `#id`: це чесна деградація, а не втрата даних.
 * Форма фільтра задає місто лише після області, тож у звичайному житті назва є.
 *
 * Недоступний довідник — не помилка сторінки: `Promise.all` тут ніколи не
 * відхиляється (`apiQuery` повертає результат, а не кидає), і будь-яка невдача
 * просто лишає відповідну мапу порожньою.
 */
export async function filterLocationNames(filters: readonly FilterRead[]): Promise<LocationNames> {
  const needsCategories = filters.some(
    (filter) => numericParam(filter.params, "category_id") !== undefined,
  );
  const regionIds = cityLookupRegions(filters).slice(0, MAX_GEO_LOOKUPS);
  const cityIds = districtLookupCities(filters).slice(0, MAX_GEO_LOOKUPS);
  const needsRegions = filters.some(
    (filter) => numericParam(filter.params, "region_id") !== undefined,
  );

  const [categories, regions, cities, districts] = await Promise.all([
    needsCategories ? apiQuery((client) => client.GET("/dictionaries/categories")) : undefined,
    needsRegions ? apiQuery((client) => client.GET("/dictionaries/regions")) : undefined,
    Promise.all(
      regionIds.map((regionId) =>
        apiQuery((client) =>
          client.GET("/dictionaries/regions/{region_id}/cities", {
            params: { path: { region_id: regionId } },
          }),
        ),
      ),
    ),
    Promise.all(
      cityIds.map((cityId) =>
        apiQuery((client) =>
          client.GET("/dictionaries/cities/{city_id}/districts", {
            params: { path: { city_id: cityId } },
          }),
        ),
      ),
    ),
  ]);

  return {
    categories: categories?.ok ? toNameMap(categories.data.items) : new Map(),
    regions: regions?.ok ? toNameMap(regions.data.items) : new Map(),
    cities: toNameMap(cities.flatMap((result) => (result.ok ? result.data.items : []))),
    districts: toNameMap(districts.flatMap((result) => (result.ok ? result.data.items : []))),
  };
}
