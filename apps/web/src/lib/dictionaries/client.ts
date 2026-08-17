"use client";

import { useEffect, useState } from "react";

import type {
  CategoryFilterRead,
  CategoryRead,
  CityRead,
  DistrictRead,
  RegionRead,
} from "@/lib/api/types";

import type { DictionaryResult } from "./contract";

/**
 * Довідники в браузері: завантаження на вимогу і кеш на час життя вкладки.
 *
 * **Чому свій кеш, а не `fetch`-кеш браузера.** Дерево категорій — ~150 КБ, і
 * форму відкривають по кілька разів поспіль (створив → повернувся → створив
 * ще). Кеш у пам'яті модуля переживає перемонтування компонента й перехід між
 * сторінками, а `no-store` на самих запитах лишається: свіжість вирішує бекенд,
 * у нього для цього є Redis і `source`.
 *
 * **Чому обіцянка, а не масив.** Два комбобокси можуть попросити той самий
 * довідник одночасно (наприклад, при відкритті форми редагування). Кешуючи
 * саме `Promise`, ми відповідаємо на обидва одним запитом.
 *
 * **Помилки — це значення, а не винятки.** Недоступний довідник не має ламати
 * форму: комбобокс просто показує причину й пропонує ввести id вручну.
 */

const cache = new Map<string, Promise<DictionaryResult<never>>>();

const NETWORK_MESSAGE = "Не вдалося завантажити довідник. Перевірте з'єднання.";

async function request<T>(url: string): Promise<DictionaryResult<T>> {
  try {
    const response = await fetch(url, { cache: "no-store" });
    const body: unknown = await response.json();
    if (isDictionaryResult<T>(body)) {
      return body;
    }
    return { ok: false, code: "unknown_error", message: NETWORK_MESSAGE };
  } catch {
    return { ok: false, code: "network_error", message: NETWORK_MESSAGE };
  }
}

function isDictionaryResult<T>(body: unknown): body is DictionaryResult<T> {
  return typeof body === "object" && body !== null && "ok" in body;
}

function load<T>(url: string): Promise<DictionaryResult<T>> {
  const cached = cache.get(url);
  if (cached) {
    return cached as Promise<DictionaryResult<T>>;
  }
  const pending = request<T>(url).then((result) => {
    // Невдачу не кешуємо: наступна спроба має сходити по-справжньому, інакше
    // одна мережева похибка «вимикала» б довідник до перезавантаження сторінки.
    if (!result.ok) {
      cache.delete(url);
    }
    return result;
  });
  cache.set(url, pending as Promise<DictionaryResult<never>>);
  return pending;
}

export interface DictionaryState<T> {
  items: T[];
  isLoading: boolean;
  /** Текст помилки або `null`. Не `Error`: показувати його однаково людині. */
  error: string | null;
}

/** Одна й та сама порожнеча на всіх — щоб `useMemo` споживачів не перераховувався даремно. */
const EMPTY: never[] = [];

/**
 * Довідник за URL. `null` замість URL означає «ще нема чого питати» —
 * саме так каскад чекає на вибір області.
 *
 * Стан скидається **під час рендеру**, а не в ефекті: інакше після зміни url
 * компонент один кадр показував би попередній довідник як уже завантажений.
 * Для списку міст це лише мигання, а для полів, які будуються за довідником
 * (додаткові фільтри категорії), — привід побудувати форму за чужим описом.
 */
function useDictionary<T>(url: string | null): DictionaryState<T> {
  const [state, setState] = useState<DictionaryState<T> & { url: string | null }>(() => ({
    url,
    items: EMPTY,
    isLoading: url !== null,
    error: null,
  }));

  if (state.url !== url) {
    setState({ url, items: EMPTY, isLoading: url !== null, error: null });
  }

  useEffect(() => {
    if (url === null) {
      return;
    }

    let active = true;
    void load<T>(url).then((result) => {
      // Область могли перемкнути, поки їхала відповідь: результат для
      // попередньої вже нікому не потрібен.
      if (!active) {
        return;
      }
      setState(
        result.ok
          ? { url, items: result.items, isLoading: false, error: null }
          : { url, items: EMPTY, isLoading: false, error: result.message },
      );
    });

    return () => {
      active = false;
    };
  }, [url]);

  return state;
}

export function useRegions(): DictionaryState<RegionRead> {
  return useDictionary<RegionRead>("/api/dictionaries/regions");
}

export function useCities(regionId: number | null): DictionaryState<CityRead> {
  return useDictionary<CityRead>(
    regionId === null ? null : `/api/dictionaries/regions/${regionId}/cities`,
  );
}

export function useDistricts(cityId: number | null): DictionaryState<DistrictRead> {
  return useDictionary<DistrictRead>(
    cityId === null ? null : `/api/dictionaries/cities/${cityId}/districts`,
  );
}

export function useCategories(): DictionaryState<CategoryRead> {
  return useDictionary<CategoryRead>("/api/dictionaries/categories");
}

/**
 * Додаткові фільтри обраної категорії. `null` — категорія ще не обрана, і
 * питати нема про що: набір полів визначає саме вона.
 *
 * Кеш тут особливо доречний: перемикаючи категорію туди-сюди, форма
 * перебудовується миттєво, бо кожен вузол їде з мережі рівно один раз.
 */
export function useCategoryFilters(categoryId: number | null): DictionaryState<CategoryFilterRead> {
  return useDictionary<CategoryFilterRead>(
    categoryId === null ? null : `/api/dictionaries/categories/${categoryId}/filters`,
  );
}
