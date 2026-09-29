import type {
  DeliveryStatus,
  ListingChange,
  ListingStatus,
  ListingType,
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
  /** Про що **товар**, а не що з ним сталося: авто, квартира чи решта. */
  listingType: ListingType | null;
  changed: ListingChange | null;
  deliveryStatus: DeliveryStatus | null;
  offset: number;
}

export type SearchParams = Record<string, string | string[] | undefined>;

/**
 * Перелік дозволених значень з **повного** словника по об'єднанню.
 *
 * 🔴 **`Record<T, true>`, а не `as const satisfies T[]` — і різниця тут не
 * стилістична: перше гейт, друге коментар.** `satisfies` перевіряє лише те, що
 * кожен елемент масиву **належить** до об'єднання, і мовчить про те, чи всі
 * члени на місці. Саме через це звідси одного разу вже випав `archived` —
 * `?listing_status=archived` тихо відкидався й показував повну історію замість
 * архівної, — а потім так само випав `cheap_price` у `TYPES`, і фільтр історії
 * за новим типом події не працював, нічого про це не кажучи.
 *
 * Тепер новий член об'єднання ламає `pnpm typecheck` тут-таки: у `Record`
 * бракуватиме ключа. Той самий прийом, що в `lib/listings/benchmark.ts` і в
 * `lib/notifications/event-badge.ts`.
 */
function allOf<T extends string>(members: Record<T, true>): readonly T[] {
  return Object.keys(members) as T[];
}

const TYPES = allOf<NotificationType>({
  new_listing: true,
  price_drop: true,
  cheap_price: true,
  price_change: true,
  content_change: true,
  listing_removed: true,
  listing_restored: true,
});
const LISTING_STATUSES = allOf<ListingStatus>({
  active: true,
  removed: true,
  archived: true,
  unknown: true,
});
const CHANGES = allOf<ListingChange>({ any: true, price: true, description: true });
const LISTING_TYPES = allOf<ListingType>({ car: true, apartment: true, other: true });
const DELIVERY_STATUSES = allOf<DeliveryStatus>({ pending: true, sent: true, failed: true });

export const EMPTY_QUERY: HistoryQuery = {
  filterId: null,
  type: null,
  listingStatus: null,
  listingType: null,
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
    listingType: oneOf(params.listing_type, LISTING_TYPES),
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
  if (query.listingType !== null) {
    params.set("listing_type", query.listingType);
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
    query.listingType !== null ||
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
 * ⚠️ Чипси стеження («Ціна у стеженні», «Знято», «Повернулося», «Опис у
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
    // ⚠️ Стоїть одразу за «Ціна впала» навмисно, і підпис відрізняється не
    // словом, а **предметом**: «впала» — це зміна в часі (у надісланому
    // оголошенні подешевшало), «дешевше за типову» — порівняння з ринком у
    // момент знахідки. Назвати цей зріз «Вигідні» чи «Ціна нижча» означало б
    // сплутати його з сусіднім, а це рівно та помилка, через яку історія вже
    // одного разу брехала про власні події.
    id: "cheap_price",
    label: "Дешевше за типову",
    type: "cheap_price",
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

/**
 * Посилання на чипс: змінює тільки свій зріз, фільтр і вкладку лишає, сторінку
 * скидає.
 *
 * ⚠️ **`listingType` тут переноситься, а не скидається** — і саме тому поля
 * перелічені поіменно, а не зібрані `...query`: чипс задає всю четвірку
 * `Narrowing` (зокрема й `null`-ями), тож розсипати над ним запит було б
 * помилкою. Але все, що не `Narrowing`, — чуже, і чипс його не чіпає: вкладка
 * «Авто» мусить пережити клік по «Ціна впала», інакше звузити авто до
 * подешевшалих неможливо.
 */
export function viewHref(query: HistoryQuery, view: HistoryView): string {
  return historyHref({
    filterId: query.filterId,
    listingType: query.listingType,
    type: view.type,
    listingStatus: view.listingStatus,
    changed: view.changed,
    deliveryStatus: view.deliveryStatus,
    offset: 0,
  });
}

/**
 * Вкладки по **типу оголошення** — окремий ряд над смужкою чипсів.
 *
 * 🔴 **Це інша вісь, ніж `HISTORY_VIEWS`, і склеювати їх не можна.** Чипси —
 * це зрізи **подій** («Ціна впала», «В архіві»), а тут — про **товар**. «Ціна
 * впала» й «Авто» не альтернативи: «авто, у яких упала ціна» — цілком
 * законний запит, і дві осі мусять поєднуватись. Один спільний ряд дав би
 * комбінаторний вибух і втратив би зміст.
 *
 * Саме тому `listingType` **не входить** у `Narrowing`: `viewHref()` скидає
 * усі поля звідти, тож вкладка злітала б від кліку на будь-який чипс. Тут той
 * самий прийом, що у `filterHref()` — міняємо своє, чуже лишаємо.
 *
 * Вкладок рівно чотири, і більше плодити не варто: на телефоні це смужка, а
 * не каталог. Власник продукту назвав три типи, «Усі» — типовий зріз.
 *
 * 📌 **Підписи лежать у `Record<ListingType, …>`, а не в масиві об'єктів** — з
 * тієї ж причини, що й `allOf()` вище: новий член `ListingType` має ламати
 * `pnpm typecheck` тут-таки, а не тихо зникати з інтерфейсу. Масив літералів
 * не зламався б ніколи — рівно так звідси колись випав `archived`.
 */
export interface ListingTypeTab {
  id: string;
  label: string;
  listingType: ListingType | null;
}

const LISTING_TYPE_LABELS: Record<ListingType, string> = {
  car: "Авто",
  apartment: "Квартири",
  other: "Інше",
};

export const LISTING_TYPE_TABS: readonly ListingTypeTab[] = [
  { id: "all", label: "Усі", listingType: null },
  ...LISTING_TYPES.map((listingType) => ({
    id: listingType,
    label: LISTING_TYPE_LABELS[listingType],
    listingType,
  })),
];

/** Яку вкладку підсвітити. Без параметра — «Усі». */
export function activeListingTypeId(query: HistoryQuery): string {
  return query.listingType ?? "all";
}

/**
 * Посилання на вкладку: міняє тільки тип, зріз і фільтр лишає, сторінку
 * скидає. Дзеркало `filterHref()` — і з тієї самої причини: вісь своя.
 */
export function listingTypeHref(query: HistoryQuery, listingType: ListingType | null): string {
  return historyHref({ ...query, listingType, offset: 0 });
}

/** Посилання на вибір фільтра: зріз лишається, сторінка скидається. */
export function filterHref(query: HistoryQuery, filterId: number | null): string {
  return historyHref({ ...query, filterId, offset: 0 });
}

export function pageHref(query: HistoryQuery, offset: number): string {
  return historyHref({ ...query, offset: Math.max(0, offset) });
}
