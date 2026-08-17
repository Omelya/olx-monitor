import type { CategoryFilterRead, FilterParams } from "@/lib/api/types";

/**
 * Категорійні фільтри OLX ↔ поля форми.
 *
 * Тут живе все знання про те, **як значення додаткового фільтра лежить у
 * `params`** — і більше ніде. Бекенд адресує ці ключі так, як їх розуміє OLX
 * (`app/olx/params.py`), тому форма мусить складати їх точно:
 *
 * | `kind` | Ключ(і) у `params` | Значення | Що вийде в запиті OLX |
 * |---|---|---|---|
 * | `range` | `name:from`, `name:to` | число | `name:from=100` |
 * | `select` | `name` | масив з одного значення | `name[0]=gas` |
 * | `multiselect` | `name` | масив значень | `name[0]=`, `name[1]=` (АБО) |
 * | `bool` | `name` | `1` | `name=1` |
 * | `text` | `name` | рядок | `name=<підрядок>` |
 *
 * ⚠️ **Одиночний enum — теж масив.** Індекс `[N]` бекенд додає лише спискам
 * (`app/olx/params.py::_indexed`), тож скаляр поїхав би як `name=gas` — форма,
 * якої в проєкті рішення немає (§1.1: `select` → `name[0]=<значення>`), і саме
 * про таку розбіжність розвідка попереджає в §3.1: невідомий OLX параметр не
 * дає ні 400, ні попередження — фільтр просто працює ширше, ніж просили.
 *
 * ⚠️ **Знятий чекбокс прибирає ключ.** `filter_bool_*=0` — це не «без
 * фільтра», а явне «ні» (§4.3.3: у категорії 6 база 61 913 оголошень, `=1`
 * лишає 6 839, `=0` — 25 300). Те саме для порожнього поля діапазону: порожній
 * рядок замість числа OLX не зрозуміє.
 */

/** Значення одного динамічного поля у формі. Тип задає й спосіб запису в `params`. */
export type ExtraValue = string | string[] | boolean;

/** Усі динамічні поля форми: ключ у `params` → значення поля. */
export type ExtraValues = Record<string, ExtraValue>;

/**
 * Форма ключа категорійного фільтра — та сама, що на бекенді
 * (`FilterParams._EXTRA_KEY_RE`). Перевіряє **тільки форму**: чи існує такий
 * фільтр у цій категорії, знає лише OLX.
 */
const CATEGORY_PARAM_KEY = /^filter_(enum|float|bool)_[a-z0-9_]+(:(from|to)|\[\d+\])?$/;

/**
 * Чи малює форма це поле мультиселектом.
 *
 * Арність бере **тільки** з `multiple` і ніколи не виводить її з `kind`: OLX
 * типізує `filter_enum_state` як `select`, але масив із нього приймає (§3.5.3).
 * `kind` описує **вигляд контрола**, а не арність параметра, — саме тому
 * бекенд і рахує `multiple` окремо, за префіксом імені
 * (`app/olx/category_filters.py::_MULTIPLE_PREFIXES`).
 */
export function isMultiple(filter: CategoryFilterRead): boolean {
  return filter.multiple;
}

export const RANGE_FROM = ":from";
export const RANGE_TO = ":to";

export function rangeFromKey(name: string): string {
  return `${name}${RANGE_FROM}`;
}

export function rangeToKey(name: string): string {
  return `${name}${RANGE_TO}`;
}

/** Чи схожий ключ на категорійний фільтр OLX (у будь-якій із форм). */
export function isCategoryParamKey(key: string): boolean {
  return CATEGORY_PARAM_KEY.test(key);
}

/** Чи є у фільтрі бодай один категорійний параметр — щоб не питати лейбли даремно. */
export function hasCategoryParams(params: FilterParams | undefined): boolean {
  return Object.keys(params ?? {}).some(isCategoryParamKey);
}

/** Ім'я фільтра без суфікса діапазону й індексу: `…_area:from` → `…_area`. */
export function baseFilterName(key: string): string {
  const withoutIndex = key.replace(/\[\d+\]$/, "");
  if (withoutIndex.endsWith(RANGE_FROM)) {
    return withoutIndex.slice(0, -RANGE_FROM.length);
  }
  if (withoutIndex.endsWith(RANGE_TO)) {
    return withoutIndex.slice(0, -RANGE_TO.length);
  }
  return withoutIndex;
}

/** Ключі `params`, які займає один фільтр. `range` — два, решта — один. */
export function paramKeysOf(filter: CategoryFilterRead): string[] {
  return filter.kind === "range"
    ? [rangeFromKey(filter.name), rangeToKey(filter.name)]
    : [filter.name];
}

/** Ключі всіх фільтрів категорії — те, чим форма розпоряджається. */
export function paramKeysOfAll(filters: readonly CategoryFilterRead[]): string[] {
  return filters.flatMap(paramKeysOf);
}

/**
 * Фільтри, які показує секція «Додаткові фільтри».
 *
 * Кого пропустити, вирішує **бекенд** прапорцем `form_provided`, а не список
 * імен тут: ціна (`filter_float_price`) і стан (`filter_enum_state`) уже мають
 * у формі власні поля. Другий контрол для того самого параметра був би полем,
 * яке іноді мовчки нічого не робить: при колізії `_apply_extra` в
 * `app/olx/params.py` лишає явне поле й пише попередження в лог.
 *
 * Тримати цей список на фронтенді означало б другий, завжди відсталий довідник:
 * коли форма отримає власне поле ще для чогось, поле з'явиться двічі — доти,
 * доки хтось не згадає підправити копію тут.
 */
export function visibleCategoryFilters(
  filters: readonly CategoryFilterRead[],
): CategoryFilterRead[] {
  return filters.filter((filter) => !filter.form_provided);
}

/** Український лейбл фільтра; немає перекладу — оригінал від OLX, а не порожнеча. */
export function filterLabel(filter: CategoryFilterRead): string {
  return filter.label_uk || filter.label || filter.name;
}

/** Те саме для одного значення `select`/`multiselect`. */
export function valueLabel(value: { value: string; label: string; label_uk?: string | null }) {
  return value.label_uk || value.label || value.value;
}

/** Підпис поля разом з одиницею виміру: «Загальна площа, м²». */
export function filterLabelWithUnit(filter: CategoryFilterRead): string {
  return filter.unit ? `${filterLabel(filter)}, ${filter.unit}` : filterLabel(filter);
}

/**
 * Збережені `params` → значення динамічних полів для цієї категорії.
 *
 * Читаємо поблажливо: `select` міг зберегтися і масивом (так пише форма), і
 * скаляром (так його міг покласти хтось через API), і в обох випадках людина
 * має побачити своє значення на місці.
 *
 * Ключі, яких у категорії немає, сюди не потрапляють — рішення про них
 * приймає `formFieldsToParams` (див. `params.ts`), а не рендер.
 */
export function extrasFromParams(
  params: FilterParams | undefined,
  filters: readonly CategoryFilterRead[],
): ExtraValues {
  const source = (params ?? {}) as Record<string, unknown>;
  const extras: ExtraValues = {};

  for (const filter of filters) {
    switch (filter.kind) {
      case "range":
        extras[rangeFromKey(filter.name)] = asText(source[rangeFromKey(filter.name)]);
        extras[rangeToKey(filter.name)] = asText(source[rangeToKey(filter.name)]);
        break;
      case "select":
      case "multiselect": {
        // Завжди список — і для одиночного enum теж: у `params` він лежить так
        // само, як множинний, інакше бекенд не додасть індекс `[0]`. Обрізаємо
        // до одного значення лише там, де OLX більшого не приймає, і питаємо
        // про це `multiple`, а не `kind` (`filter_enum_state` — `select`, який
        // приймає масив).
        const values = asValues(source[filter.name]);
        extras[filter.name] = isMultiple(filter) ? values : values.slice(0, 1);
        break;
      }
      case "bool":
        extras[filter.name] = isChecked(source[filter.name]);
        break;
      case "text":
        extras[filter.name] = asText(source[filter.name]);
        break;
    }
  }

  return extras;
}

/**
 * Порожні значення полів одного фільтра — «умови немає».
 *
 * Форма для кожного `kind` тримає свій тип (`extrasFromParams` вище), тож
 * очистити поле «взагалі» не можна: `""` у чекбоксі й `false` у списку однаково
 * зламали б контрол. Тому порожнеча описана тут поруч із заповненням — щоб два
 * місця, які мусять знати той самий набір типів, лежали в одному файлі.
 *
 * Використовує кнопка «Прибрати умову» в попередженні про зникле значення
 * (`filter-warnings.tsx`): вона чистить **поле форми**, а збереження лишається
 * окремою свідомою дією людини.
 */
export function clearedExtras(filter: CategoryFilterRead): ExtraValues {
  switch (filter.kind) {
    case "range":
      return { [rangeFromKey(filter.name)]: "", [rangeToKey(filter.name)]: "" };
    case "select":
    case "multiselect":
      return { [filter.name]: [] };
    case "bool":
      return { [filter.name]: false };
    case "text":
      return { [filter.name]: "" };
  }
}

/** Чи задане значення поля. Порожнє = «фільтра немає», а не «фільтр із порожнім значенням». */
export function isExtraSet(value: ExtraValue | undefined): boolean {
  if (typeof value === "boolean") {
    return value;
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  return (value ?? "").trim() !== "";
}

/**
 * Одне динамічне поле → запис у `params`. Порожнє значення **прибирає** ключ.
 *
 * Тип значення й вирішує форму запису — саме тому `select` тримається в формі
 * рядком, а сюди приходить масивом: у `params` він мусить лягти списком, щоб
 * бекенд додав індекс.
 */
export function applyExtraParam(
  params: Record<string, unknown>,
  key: string,
  value: ExtraValue,
): void {
  if (!isExtraSet(value)) {
    delete params[key];
    return;
  }
  if (typeof value === "boolean") {
    // Саме `1`, а не `true`: живою перевіркою фільтрує тільки одиниця (§4.3.3).
    params[key] = 1;
    return;
  }
  if (Array.isArray(value)) {
    params[key] = [...value];
    return;
  }
  const text = value.trim();
  // Межі діапазону — числа: `"100"` в JSONB виглядав би рядком, а бекенд чекає
  // число (`filter_float_*` — це `float` за constraints OLX). Кома як
  // роздільник дробової частини — те саме, що вже дозволено в полях ціни.
  params[key] = isRangeKey(key) ? Number(text.replace(",", ".")) : text;
}

export function isRangeKey(key: string): boolean {
  return key.endsWith(RANGE_FROM) || key.endsWith(RANGE_TO);
}

/** Лейбли категорійних фільтрів для місць, де довідника під рукою немає (список фільтрів). */
export interface CategoryFilterLabels {
  [name: string]: {
    label: string;
    unit?: string | null;
    values?: Record<string, string>;
  };
}

export function toCategoryFilterLabels(
  filters: readonly CategoryFilterRead[],
): CategoryFilterLabels {
  const labels: CategoryFilterLabels = {};
  for (const filter of filters) {
    labels[filter.name] = {
      label: filterLabel(filter),
      unit: filter.unit,
      values: Object.fromEntries(
        (filter.values ?? []).map((value) => [value.value, valueLabel(value)]),
      ),
    };
  }
  return labels;
}

function asText(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

/** Значення enum: і масив, і скаляр — до списку рядків. */
function asValues(value: unknown): string[] {
  if (value === null || value === undefined || typeof value === "boolean") {
    return [];
  }
  const items = Array.isArray(value) ? value : [value];
  return items.filter((item) => item !== null && item !== undefined).map(String);
}

/** `1`, `"1"`, `true` — увімкнено; `0` і відсутність — ні. */
function isChecked(value: unknown): boolean {
  return value === true || value === 1 || value === "1";
}
