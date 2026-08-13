import type { Currency, FilterParams } from "@/lib/api/types";
import { formatPrice } from "@/lib/format";
import type { FilterFormInput, FilterFormValues } from "@/lib/validation/filter";

/**
 * Міст між формою фільтра і `FilterParams` бекенду.
 *
 * Головне тут — **не загубити чужі параметри**. `PUT /filters/{id}` замінює
 * `params` цілком, а форма показує лише вісім полів із десятка можливих
 * (`state`, `owner_type`, `sort_by`, категорійні `filter_enum_*`). Якби форма
 * надсилала тільки свої поля, редагування назви тихо стирало б решту. Тому
 * редаговані ключі накладаються **поверх** наявних параметрів.
 */

/** Ключі, які редагує форма. Усе інше переноситься зі старого фільтра як є. */
const EDITABLE_PARAM_KEYS = [
  "query",
  "category_id",
  "region_id",
  "city_id",
  "district_id",
  "price_from",
  "price_to",
  "currency",
] as const;

/** Людські назви для параметрів, яких у формі немає, — щоб було зрозуміло, що збережеться. */
const READ_ONLY_PARAM_LABELS: Record<string, string> = {
  state: "стан товару",
  owner_type: "тип продавця",
  sort_by: "сортування",
};

function asText(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

/** `FilterParams` → початкові значення форми (усе рядками, як їх тримає `<input>`). */
export function paramsToFormFields(
  params: FilterParams | undefined,
): Pick<FilterFormInput, (typeof EDITABLE_PARAM_KEYS)[number]> {
  return {
    query: asText(params?.query),
    category_id: asText(params?.category_id),
    region_id: asText(params?.region_id),
    city_id: asText(params?.city_id),
    district_id: asText(params?.district_id),
    price_from: asText(params?.price_from),
    price_to: asText(params?.price_to),
    currency: (params?.currency ?? "") as "" | Currency,
  };
}

/** Значення форми поверх наявних параметрів. Порожнє поле = параметр прибрати. */
export function formFieldsToParams(values: FilterFormValues, base?: FilterParams): FilterParams {
  const params: Record<string, unknown> = { ...(base ?? {}) };

  const apply = (key: string, value: string | number | null) => {
    if (value === null || value === "") {
      delete params[key];
    } else {
      params[key] = value;
    }
  };

  apply("query", values.query);
  apply("category_id", values.category_id);
  apply("region_id", values.region_id);
  apply("city_id", values.city_id);
  apply("district_id", values.district_id);
  apply("price_from", values.price_from);
  apply("price_to", values.price_to);
  apply("currency", values.currency);

  // Бекенд відхиляє район без міста — прибираємо разом із містом,
  // інакше очищення поля «місто» давало б 422 на ровному місці.
  if (params.city_id === undefined) {
    delete params.district_id;
  }

  return params as FilterParams;
}

/** Параметри, яких форма не показує, але які збережуться при збереженні. */
export function readOnlyParamLabels(params: FilterParams | undefined): string[] {
  if (!params) {
    return [];
  }
  const editable = new Set<string>(EDITABLE_PARAM_KEYS);
  return Object.entries(params)
    .filter(([key, value]) => !editable.has(key) && value !== null && value !== undefined)
    .map(([key]) => READ_ONLY_PARAM_LABELS[key] ?? key);
}

export interface ParamSummaryItem {
  label: string;
  value: string;
}

const STATE_LABELS: Record<string, string> = { new: "нові", used: "вживані" };
const OWNER_TYPE_LABELS: Record<string, string> = { private: "приватні", business: "магазини" };

/** Стислий опис фільтра для списку: тільки те, що справді задано. */
export function summarizeParams(params: FilterParams | undefined): ParamSummaryItem[] {
  if (!params) {
    return [];
  }
  const items: ParamSummaryItem[] = [];
  const push = (label: string, value: string | undefined) => {
    if (value) {
      items.push({ label, value });
    }
  };

  push("запит", typeof params.query === "string" ? params.query : undefined);
  push("категорія", params.category_id ? `#${params.category_id}` : undefined);
  push("регіон", params.region_id ? `#${params.region_id}` : undefined);
  push("місто", params.city_id ? `#${params.city_id}` : undefined);
  push("ціна", formatPriceRange(params));
  push(
    "стан",
    Array.isArray(params.state) && params.state.length > 0
      ? params.state.map((state) => STATE_LABELS[state] ?? state).join(", ")
      : undefined,
  );
  push(
    "продавець",
    typeof params.owner_type === "string"
      ? (OWNER_TYPE_LABELS[params.owner_type] ?? params.owner_type)
      : undefined,
  );

  return items;
}

function formatPriceRange(params: FilterParams): string | undefined {
  const currency = typeof params.currency === "string" ? ` ${params.currency}` : "";
  const from = typeof params.price_from === "number" ? formatPrice(params.price_from) : null;
  const to = typeof params.price_to === "number" ? formatPrice(params.price_to) : null;

  if (from !== null && to !== null) {
    return `${from}–${to}${currency}`;
  }
  if (from !== null) {
    return `від ${from}${currency}`;
  }
  if (to !== null) {
    return `до ${to}${currency}`;
  }
  return undefined;
}
