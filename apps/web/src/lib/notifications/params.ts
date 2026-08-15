import type { DeliveryStatus, ListingChange, ListingStatus } from "@/lib/api/types";
import { HISTORY_ROUTE } from "@/lib/routes";

/**
 * Стан розділу «Історія» живе в адресному рядку, а не в React-стані.
 *
 * Тому фільтри — це звичайні посилання, сторінка лишається серверною, а
 * «поділитися посиланням на видалені оголошення» працює само собою. Імена
 * параметрів навмисно ті самі, що в API: URL сторінки читається як опис
 * запиту, і зайвого словника «наше ім'я ↔ ім'я бекенду» не існує.
 *
 * ⚠️ Усе, що приходить із `searchParams`, — це ввід користувача. Тому кожне
 * значення тут звіряється з переліком і мовчки відкидається, якщо не підходить:
 * `?listing_status=; drop table` має дати повну історію, а не 422 від бекенду.
 */

export const PAGE_SIZE = 20;

export interface HistoryQuery {
  filterId: number | null;
  listingStatus: ListingStatus | null;
  changed: ListingChange | null;
  deliveryStatus: DeliveryStatus | null;
  offset: number;
}

export type SearchParams = Record<string, string | string[] | undefined>;

const LISTING_STATUSES = ["active", "removed", "unknown"] as const satisfies ListingStatus[];
const CHANGES = ["any", "price", "description"] as const satisfies ListingChange[];
const DELIVERY_STATUSES = ["pending", "sent", "failed"] as const satisfies DeliveryStatus[];

export const EMPTY_QUERY: HistoryQuery = {
  filterId: null,
  listingStatus: null,
  changed: null,
  deliveryStatus: null,
  offset: 0,
};

function first(value: string | string[] | undefined): string | null {
  const single = Array.isArray(value) ? value[0] : value;
  return single ?? null;
}

function oneOf<T extends string>(value: string | string[] | undefined, allowed: readonly T[]) {
  const candidate = first(value);
  return candidate !== null && (allowed as readonly string[]).includes(candidate)
    ? (candidate as T)
    : null;
}

function positiveInt(value: string | string[] | undefined): number | null {
  const candidate = first(value);
  if (candidate === null || !/^\d+$/.test(candidate)) {
    return null;
  }
  const parsed = Number(candidate);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export function parseHistoryQuery(params: SearchParams): HistoryQuery {
  return {
    filterId: positiveInt(params.filter_id),
    listingStatus: oneOf(params.listing_status, LISTING_STATUSES),
    changed: oneOf(params.changed, CHANGES),
    deliveryStatus: oneOf(params.delivery_status, DELIVERY_STATUSES),
    // Зсув округлюємо донизу до цілої сторінки: інакше «наступна» з кривого
    // `?offset=7` тасувала б рядки між сторінками.
    offset: Math.floor((positiveInt(params.offset) ?? 0) / PAGE_SIZE) * PAGE_SIZE,
  };
}

export function historyHref(query: HistoryQuery): string {
  const params = new URLSearchParams();
  if (query.filterId !== null) {
    params.set("filter_id", String(query.filterId));
  }
  if (query.listingStatus !== null) {
    params.set("listing_status", query.listingStatus);
  }
  if (query.changed !== null) {
    params.set("changed", query.changed);
  }
  if (query.deliveryStatus !== null) {
    params.set("delivery_status", query.deliveryStatus);
  }
  if (query.offset > 0) {
    params.set("offset", String(query.offset));
  }
  const search = params.toString();
  return search ? `${HISTORY_ROUTE}?${search}` : HISTORY_ROUTE;
}

/** Чи звужена вибірка хоч чимось — від цього залежить, який показати порожній стан. */
export function isNarrowed(query: HistoryQuery): boolean {
  return (
    query.filterId !== null ||
    query.listingStatus !== null ||
    query.changed !== null ||
    query.deliveryStatus !== null
  );
}

/** Тільки те, що звужує вибірку: зсув сторінки скидається при зміні фільтра. */
type Narrowing = Pick<HistoryQuery, "listingStatus" | "changed" | "deliveryStatus">;

export interface HistoryView extends Narrowing {
  id: string;
  label: string;
}

/**
 * Чипси над списком. Кожен вмикає рівно один параметр — бо саме так їх і
 * читають: «покажи видалені», «покажи, де впала ціна». Комбінації API вміє
 * (і зібраний руками URL спрацює), але в інтерфейсі вони лише плутали б.
 */
export const HISTORY_VIEWS: readonly HistoryView[] = [
  { id: "all", label: "Усі", listingStatus: null, changed: null, deliveryStatus: null },
  { id: "active", label: "Активні", listingStatus: "active", changed: null, deliveryStatus: null },
  {
    id: "removed",
    label: "Видалені",
    listingStatus: "removed",
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "price",
    label: "Ціна змінилася",
    listingStatus: null,
    changed: "price",
    deliveryStatus: null,
  },
  {
    id: "description",
    label: "Опис змінено",
    listingStatus: null,
    changed: "description",
    deliveryStatus: null,
  },
  {
    id: "failed",
    label: "Не надіслані",
    listingStatus: null,
    changed: null,
    deliveryStatus: "failed",
  },
];

/** Який чипс підсвітити. `null` — URL зібраний руками й під жоден не підпадає. */
export function activeViewId(query: HistoryQuery): string | null {
  const view = HISTORY_VIEWS.find(
    (candidate) =>
      candidate.listingStatus === query.listingStatus &&
      candidate.changed === query.changed &&
      candidate.deliveryStatus === query.deliveryStatus,
  );
  return view?.id ?? null;
}

/** Посилання на чипс: змінює тільки свій зріз, фільтр лишає, сторінку скидає. */
export function viewHref(query: HistoryQuery, view: HistoryView): string {
  return historyHref({
    filterId: query.filterId,
    listingStatus: view.listingStatus,
    changed: view.changed,
    deliveryStatus: view.deliveryStatus,
    offset: 0,
  });
}

/** Посилання на вибір фільтра: зріз лишається, сторінка скидається. */
export function filterHref(query: HistoryQuery, filterId: number | null): string {
  return historyHref({ ...query, filterId, offset: 0 });
}

export function pageHref(query: HistoryQuery, offset: number): string {
  return historyHref({ ...query, offset: Math.max(0, offset) });
}
