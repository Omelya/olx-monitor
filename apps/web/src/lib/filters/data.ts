import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { FilterRead } from "@/lib/api/types";

import { toCategoryFilterLabels, type CategoryFilterLabels } from "./category-params";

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
