import type { Currency, FilterParams, ItemState, OwnerType } from "@/lib/api/types";
import { formatPrice } from "@/lib/format";
import type { FilterFormInput, FilterFormValues } from "@/lib/validation/filter";

import {
  applyExtraParam,
  baseFilterName,
  isCategoryParamKey,
  isRangeKey,
  RANGE_FROM,
  RANGE_TO,
  type CategoryFilterLabels,
} from "./category-params";
import { EMPTY_LOCATION_NAMES, locationLabel, numericParam, type LocationNames } from "./locations";

/**
 * Міст між формою фільтра і `FilterParams` бекенду.
 *
 * Головне тут — **не загубити чужі параметри**. `PUT /filters/{id}` замінює
 * `params` цілком, а форма показує не всі поля (`sort_by` лишається поза
 * нею). Якби форма надсилала тільки свої поля, редагування назви тихо
 * стирало б решту. Тому редаговані ключі накладаються **поверх** наявних
 * параметрів.
 *
 * Категорійні фільтри це правило не порушують, а підсилюють: редагованих
 * ключів стало більше, і вони **змінні** — набір визначає обрана категорія.
 * Звідси два наслідки, і обидва перевірені e2e-тестами:
 *
 * 1. Секція додаткових фільтрів надсилає **всі** свої ключі, зокрема порожні:
 *    порожнє поле = «прибрати ключ». Ключі, яких вона не надіслала (бо
 *    довідник категорії не приїхав), лишаються недоторканими.
 * 2. **Зміна категорії прибирає категорійні ключі старої.** Фільтр із чужої
 *    категорії OLX не просто ігнорує — він відповідає 400 (`Dynamic filters
 *    not applicable for category N`), тобто мовчки лишений ключ ламає фільтр
 *    цілком. Це єдине місце, де ми **видаляємо** чуже, і робимо це лише тоді,
 *    коли людина сама змінила категорію.
 */

/** Ключі, які форма редагує завжди. Категорійні додаються поверх — див. `formFieldsToParams`. */
const EDITABLE_PARAM_KEYS = [
  "query",
  "category_id",
  "region_id",
  "city_id",
  "district_id",
  "distance",
  "price_from",
  "price_to",
  "currency",
  "state",
  "owner_type",
] as const;

/** Людські назви для параметрів, яких у формі немає, — щоб було зрозуміло, що збережеться. */
const READ_ONLY_PARAM_LABELS: Record<string, string> = {
  sort_by: "сортування",
};

function asText(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

/**
 * `state` форми — завжди масив, але старий фільтр міг зберегти скаляр
 * (ручний виклик API чи дані до появи мультивибору). Приймаємо обидві форми,
 * щоб редагування такого фільтра не падало і не губило значення мовчки.
 */
function asStateList(value: unknown): ItemState[] {
  if (Array.isArray(value)) {
    return value as ItemState[];
  }
  return typeof value === "string" && value !== "" ? [value as ItemState] : [];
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
    // `0` у `params` не зберігається (див. `formFieldsToParams`), тож сюди він
    // прилітає хіба що з ручного виклику API — і тоді має бути видимим у полі.
    distance: asText(params?.distance),
    price_from: asText(params?.price_from),
    price_to: asText(params?.price_to),
    currency: (params?.currency ?? "") as "" | Currency,
    state: asStateList(params?.state),
    owner_type: (params?.owner_type ?? "") as "" | OwnerType,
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

  // Категорія змінилася — фільтри старої більше не застосовні (400 від OLX),
  // тому їх прибираємо всі, а не лише ті, які встигла показати форма.
  if (categoryChanged(base, values.category_id)) {
    for (const key of Object.keys(params)) {
      if (isCategoryParamKey(key)) {
        delete params[key];
      }
    }
  }

  apply("query", values.query);
  apply("category_id", values.category_id);
  apply("region_id", values.region_id);
  apply("city_id", values.city_id);
  apply("district_id", values.district_id);
  // `0` ≡ «без радіуса» (§3.6.2 розвідки: `visible_total_count` при `0` і без
  // параметра однаковий), тому нулем його не зберігаємо — прибираємо ключ. Та
  // сама доктрина, що для `filter_bool_*`: «без фільтра» — відсутність ключа.
  apply("distance", values.distance === 0 ? null : values.distance);
  apply("price_from", values.price_from);
  apply("price_to", values.price_to);
  apply("currency", values.currency);
  apply("owner_type", values.owner_type);

  // Порожній масив = «без обмеження за станом», як і порожній рядок для решти полів.
  if (values.state.length === 0) {
    delete params.state;
  } else {
    params.state = values.state;
  }

  for (const [key, value] of Object.entries(values.extras ?? {})) {
    applyExtraParam(params, key, value);
  }

  // Бекенд відхиляє район і радіус без міста — прибираємо разом із містом,
  // інакше очищення поля «місто» давало б 422 на ровному місці.
  if (params.city_id === undefined) {
    delete params.district_id;
    delete params.distance;
  }

  return params as FilterParams;
}

function categoryChanged(base: FilterParams | undefined, next: number | null): boolean {
  const previous = typeof base?.category_id === "number" ? base.category_id : null;
  return previous !== next;
}

/**
 * Параметри, яких форма не показує, але які збережуться при збереженні.
 *
 * `isHandled` каже, які ключі форма таки редагує **зараз**: набір категорійних
 * полів залежить від обраної категорії й від того, чи приїхав її довідник.
 * Категорійний ключ, якого немає в довіднику (снімок неповний, OLX змінився),
 * сюди потрапляє сирим ім'ям — це чесніше, ніж змовчати про те, що збережеться.
 */
export function readOnlyParamLabels(
  params: FilterParams | undefined,
  isHandled: (key: string) => boolean = () => false,
): string[] {
  if (!params) {
    return [];
  }
  const editable = new Set<string>(EDITABLE_PARAM_KEYS);
  return Object.entries(params)
    .filter(
      ([key, value]) =>
        !editable.has(key) && !isHandled(key) && value !== null && value !== undefined,
    )
    .map(([key]) => READ_ONLY_PARAM_LABELS[key] ?? key);
}

export interface ParamSummaryItem {
  label: string;
  value: string;
}

const STATE_LABELS: Record<string, string> = { new: "нові", used: "вживані" };
const OWNER_TYPE_LABELS: Record<string, string> = { private: "приватні", business: "магазини" };

/**
 * Стислий опис фільтра для списку: тільки те, що справді задано.
 *
 * `labels` — довідник категорії, якщо він під рукою (сторінка списку тягне
 * його разом із фільтрами). Без нього категорійні фільтри показуються сирими
 * іменами OLX: гірше за переклад, але краще, ніж змовчати про задане звуження.
 *
 * `names` — назви категорії, області, міста й району (`filterLocationNames`).
 * Без них — і для кожного окремого id, якого в довіднику не знайшлося, —
 * лишається `#id`: те саме fail-open, що й для категорійних фільтрів. Місто
 * без області має назву лише зрідка (довідник міст параметризований областю —
 * див. докстрінг `filterLocationNames`), тож `#id` тут не виняток, а
 * передбачений стан.
 */
export function summarizeParams(
  params: FilterParams | undefined,
  labels: CategoryFilterLabels = {},
  names: LocationNames = EMPTY_LOCATION_NAMES,
): ParamSummaryItem[] {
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
  push("категорія", locationLabel(numericParam(params, "category_id"), names.categories));
  push("регіон", locationLabel(numericParam(params, "region_id"), names.regions));
  push("місто", locationLabel(numericParam(params, "city_id"), names.cities));
  // Район у зведенні досі не показувався взагалі — а це задане звуження, і
  // мовчати про нього не можна так само, як про місто.
  push("район", locationLabel(numericParam(params, "district_id"), names.districts));
  push("радіус", formatDistance(params));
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

  for (const item of summarizeCategoryParams(params, labels)) {
    push(item.label, item.value);
  }

  return items;
}

/**
 * Категорійні фільтри у стислому вигляді. `name:from` і `name:to` зводяться в
 * один запис («100–200 м²»): два ярлики на одну людську думку — це шум.
 */
function summarizeCategoryParams(
  params: FilterParams,
  labels: CategoryFilterLabels,
): ParamSummaryItem[] {
  const grouped = new Map<string, Record<string, unknown>>();

  for (const [key, value] of Object.entries(params as Record<string, unknown>)) {
    if (!isCategoryParamKey(key) || value === null || value === undefined) {
      continue;
    }
    const name = baseFilterName(key);
    const group = grouped.get(name) ?? {};
    // Індексована форма (`name[0]`) від інших клієнтів зводиться до списку —
    // інакше кожне значення стало б окремим ярликом.
    const slot = isRangeKey(key) ? key.slice(name.length) : "value";
    group[slot] = slot === "value" && slot in group ? [group[slot], value].flat() : value;
    grouped.set(name, group);
  }

  const summary: ParamSummaryItem[] = [];
  for (const [name, group] of grouped) {
    const known = labels[name];
    const label = known?.label ?? name;
    const value = describeGroup(group, known);
    if (value) {
      summary.push({ label, value });
    }
  }
  return summary;
}

function describeGroup(
  group: Record<string, unknown>,
  known: CategoryFilterLabels[string] | undefined,
): string | undefined {
  if (RANGE_FROM in group || RANGE_TO in group) {
    const unit = known?.unit ? ` ${known.unit}` : "";
    const from = group[RANGE_FROM];
    const to = group[RANGE_TO];
    if (from !== undefined && to !== undefined) {
      return `${from}–${to}${unit}`;
    }
    if (from !== undefined) {
      return `від ${from}${unit}`;
    }
    return to === undefined ? undefined : `до ${to}${unit}`;
  }

  const raw = group.value;
  if (raw === undefined) {
    return undefined;
  }
  // `1` — це наш спосіб сказати «так» у `filter_bool_*`; показувати одиницю
  // людині немає сенсу.
  if (raw === 1 || raw === "1" || raw === true) {
    return "так";
  }
  const values = (Array.isArray(raw) ? raw : [raw]).map((item) => String(item));
  return values.map((value) => known?.values?.[value] ?? value).join(", ") || undefined;
}

/**
 * Радіус — «+30 км». `0` не показуємо: це «тільки моє місто», тобто рівно те,
 * що вже сказав ярлик міста. Форма нуль і не зберігає (`formFieldsToParams`),
 * але у `params` з ручного виклику API він трапитись може.
 */
function formatDistance(params: FilterParams): string | undefined {
  const distance = numericParam(params, "distance");
  return distance === undefined || distance === 0 ? undefined : `+${distance} км`;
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
