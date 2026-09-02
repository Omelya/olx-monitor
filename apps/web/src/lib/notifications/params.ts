import type {
  DeliveryStatus,
  ListingChange,
  ListingStatus,
  NotificationType,
} from "@/lib/api/types";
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

/**
 * Скільки подій на сторінці повної історії одного оголошення.
 *
 * Більше, ніж оголошень у списку, і навмисно: подія — це один рядок, а не
 * картка з фото, і оголошення з двома десятками змін ціни має вміститися на
 * одну сторінку. Гортати історію, яку щойно розгорнув, — це крок назад.
 */
export const EVENTS_PAGE_SIZE = 50;

export interface HistoryQuery {
  filterId: number | null;
  /** Тип **події**, а не стан оголошення: «про що ми написали». */
  type: NotificationType | null;
  listingStatus: ListingStatus | null;
  changed: ListingChange | null;
  deliveryStatus: DeliveryStatus | null;
  offset: number;
}

export type SearchParams = Record<string, string | string[] | undefined>;

const TYPES = [
  "new_listing",
  "price_drop",
  "price_change",
  "content_change",
  "listing_removed",
  "listing_restored",
] as const satisfies NotificationType[];
// ⚠️ Перелік мусить лишатися **повним**, а `satisfies` цього не стереже: він
// перевіряє лише те, що кожен член належить об'єднанню, а не те, що всі члени
// на місці. Саме так звідси й випав `archived` — `?listing_status=archived`
// мовчки відкидався й показував повну історію замість архівної.
const LISTING_STATUSES = [
  "active",
  "removed",
  "archived",
  "unknown",
] as const satisfies ListingStatus[];
const CHANGES = ["any", "price", "description"] as const satisfies ListingChange[];
const DELIVERY_STATUSES = ["pending", "sent", "failed"] as const satisfies DeliveryStatus[];

export const EMPTY_QUERY: HistoryQuery = {
  filterId: null,
  type: null,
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
    type: oneOf(params.type, TYPES),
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
  if (query.type !== null) {
    params.set("type", query.type);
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
    query.type !== null ||
    query.listingStatus !== null ||
    query.changed !== null ||
    query.deliveryStatus !== null
  );
}

/** Тільки те, що звужує вибірку: зсув сторінки скидається при зміні фільтра. */
type Narrowing = Pick<HistoryQuery, "type" | "listingStatus" | "changed" | "deliveryStatus">;

export interface HistoryView extends Narrowing {
  id: string;
  label: string;
}

/**
 * Чипси над списком. Кожен вмикає рівно один параметр — бо саме так їх і
 * читають: «покажи видалені», «покажи, де впала ціна». Комбінації API вміє
 * (і зібраний руками URL спрацює), але в інтерфейсі вони лише плутали б.
 *
 * ⚠️ «Ціна впала» і «Ціна змінилася відтоді» стоять поруч навмисно, і це
 * **різні** зрізи. Перший — події, про які ми написали користувачеві (`type`);
 * другий — оголошення, ціна яких розійшлася з надісланою вже потім
 * (`changed`), і про це ми не писали нікому. Сплутати їх легко, тому вони й
 * сусіди: різницю видно одразу, щойно перемкнути.
 *
 * ⚠️ **Слово «відтоді» в цих двох підписах — не багатослівність.** Відколи
 * рядок історії показує версію самої події, у картці стоять значки обох родів:
 * «Назву змінено» — про те, що змінилося **в** події, і «…відтоді» — про те,
 * що змінилося **після** неї. Чипс вмикає саме другий зріз, і підпис має
 * збігатися зі значком, який людина побачить у відібраних рядках: назви
 * «Ціна змінилася» на чипсі й «Ціна змінилася відтоді» в картці читалися б як
 * два різні поняття.
 *
 * ⚠️ Чотири чипси стеження («Ціна у стеженні», «Знято», «Повернулося», «Опис у
 * стеженні») названі саме так, а не «Ціна змінилася» й «Опис змінено»: два
 * останні імені вже зайняті зрізами `changed`, і два різні чипси з однаковим
 * підписом означали б, що людина навмання тисне то один, то другий. Слово
 * «стеження» тут — не прикраса, а єдине, що їх розрізняє.
 */
export const HISTORY_VIEWS: readonly HistoryView[] = [
  { id: "all", label: "Усі", type: null, listingStatus: null, changed: null, deliveryStatus: null },
  {
    id: "price_drop",
    label: "Ціна впала",
    type: "price_drop",
    listingStatus: null,
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "price_change",
    label: "Ціна у стеженні",
    type: "price_change",
    listingStatus: null,
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "listing_removed",
    label: "Знято",
    type: "listing_removed",
    listingStatus: null,
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "listing_restored",
    label: "Повернулося",
    type: "listing_restored",
    listingStatus: null,
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "content_change",
    label: "Опис у стеженні",
    type: "content_change",
    listingStatus: null,
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "active",
    label: "Активні",
    type: null,
    listingStatus: "active",
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "removed",
    label: "Видалені",
    type: null,
    listingStatus: "removed",
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "archived",
    label: "В архіві",
    type: null,
    listingStatus: "archived",
    changed: null,
    deliveryStatus: null,
  },
  {
    id: "price",
    label: "Ціна змінилася відтоді",
    type: null,
    listingStatus: null,
    changed: "price",
    deliveryStatus: null,
  },
  {
    id: "description",
    label: "Опис змінено відтоді",
    type: null,
    listingStatus: null,
    changed: "description",
    deliveryStatus: null,
  },
  {
    id: "failed",
    label: "Не надіслані",
    type: null,
    listingStatus: null,
    changed: null,
    deliveryStatus: "failed",
  },
];

/** Який чипс підсвітити. `null` — URL зібраний руками й під жоден не підпадає. */
export function activeViewId(query: HistoryQuery): string | null {
  const view = HISTORY_VIEWS.find(
    (candidate) =>
      candidate.type === query.type &&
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
    type: view.type,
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
