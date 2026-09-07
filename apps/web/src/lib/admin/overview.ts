/**
 * Розбір відповіді `GET /admin/overview` у те, що можна намалювати.
 *
 * Модуль **чистий** навмисно — без `server-only` й без мережі, — щоб розкладка
 * перевірялася через `node --test` (`apps/web/test/`), як і `auth/profile.ts`.
 * Сам похід у API живе на сторінці.
 *
 * 🔴 **Головне, що тут відбувається: `null` не перетворюється на `0`.** Бекенд
 * віддає **200 із `null`** у частині полів, коли Redis не відповів, і робить це
 * свідомо — цей екран дивляться саме тоді, коли щось уже зламалося. Нуль
 * вільних слотів і «не знаємо, скільки їх» — протилежні висновки: за першим
 * ідуть гасити пожежу, за другим — піднімати Redis. Тому кожне число, яке має
 * право бути невідомим, їде далі як `MetricValue` з явним станом `unknown`, і
 * жоден `?? 0` у цьому файлі не з'явиться.
 */

import type {
  AdminOverviewRead,
  OlxOverviewRead,
  PollHealthRead,
  PollingOverviewRead,
  QueueOverviewRead,
} from "@/lib/api/types";

/**
 * Одне число дашборда разом із відповіддю на питання «а чи знаємо ми його».
 *
 * Об'єднання, а не `number | null`, рівно для того, щоб місце показу не могло
 * випадково надрукувати `null` як `0`: у стані `unknown` поля `value` просто
 * не існує, і TypeScript не дасть його прочитати без перевірки.
 */
export type MetricValue =
  | { known: true; value: number }
  | {
      known: false;
      /** Чому числа немає — це підпис для людини, а не технічна деталь. */
      reason: string;
    };

/** Причини, з яких число буває невідомим. Їх рівно дві, і вони різні. */
export const REDIS_UNAVAILABLE = "Redis не відповів — значення невідоме";
export const NO_POLLS_IN_WINDOW = "За вікно не було жодного походу";

/** `number | null` з API → `MetricValue` із поясненням, чому порожньо. */
export function metric(value: number | null | undefined, reason: string): MetricValue {
  return value === null || value === undefined ? { known: false, reason } : { known: true, value };
}

/**
 * Дозволені вікна перемикача.
 *
 * ⚠️ Бекенд приймає будь-яке число від 1 до 168 і **підтягує** значення поза
 * діапазоном до межі замість помилки. Перемикач пропонує три звичні точки, але
 * малює той підпис, який повернувся у відповіді (`window_hours`), а не той, що
 * пішов у запиті, — інакше після підтягування екран показував би не те вікно,
 * яке насправді пораховане.
 */
export const WINDOW_OPTIONS = [
  { hours: 1, label: "1 година" },
  { hours: 24, label: "24 години" },
  { hours: 168, label: "7 днів" },
] as const;

export const DEFAULT_WINDOW_HOURS = 24;
export const MIN_WINDOW_HOURS = 1;
export const MAX_WINDOW_HOURS = 168;

/**
 * `?window_hours=` з адреси → число, яке не соромно відправити в API.
 *
 * Сміття й порожнеча дають дефолт, а не помилку: зіпсований параметр в адресі —
 * не привід не показати екран, по якому діагностують сервіс. Значення поза
 * діапазоном затискається тут-таки, щоб не покладатися на мовчазне підтягування
 * на бекенді: воно є, але кнопка перемикача має підсвітитися ще до відповіді.
 */
export function parseWindowHours(raw: string | string[] | undefined): number {
  const first = Array.isArray(raw) ? raw[0] : raw;
  // ⚠️ Порожній рядок відсіюється **до** `Number()`, бо `Number("")` — це `0`,
  // а не `NaN`. Без цього рядка `?window_hours=` (параметр є, значення немає)
  // затиснувся б до нижньої межі й тихо показав годинне вікно замість доби —
  // тобто порожнеча означала б «одна година», хоч людина не просила нічого.
  if (first === undefined || first.trim() === "") {
    return DEFAULT_WINDOW_HOURS;
  }
  const value = Number(first);
  if (!Number.isFinite(value)) {
    return DEFAULT_WINDOW_HOURS;
  }
  return Math.min(MAX_WINDOW_HOURS, Math.max(MIN_WINDOW_HOURS, Math.trunc(value)));
}

/** Група «походи за вікно», розкладена в підписані числа. */
export interface PollingView {
  total: number;
  ok: number;
  failed: number;
  skipped: number;
  locked: number;
  busy: number;
  skippedBackoff: number;
  /** `null` — за вікно не було жодного походу, а не нульова успішність. */
  successRate: MetricValue;
  requests: number;
  blocked: number;
  retries: number;
  durationP50Ms: MetricValue;
  durationP95Ms: MetricValue;
}

/** Група «слоти до OLX». `slotsTotal` відоме завжди — воно з конфіга, не з Redis. */
export interface OlxView {
  slotsTotal: number;
  slotsBusy: MetricValue;
  slotsFree: MetricValue;
  activePolls: MetricValue;
  filtersBackedOff: MetricValue;
}

/** Вердикт сторожа. Весь об'єкт буває `null` — тоді висновку просто немає. */
export interface HealthView {
  state: string;
  verdict: string;
  checkedAt: string;
  changedAt: string;
  /** Власне вікно сторожа у хвилинах — воно **не** дорівнює `windowHours` знімка. */
  windowMinutes: number;
  total: number;
  ok: number;
  successRate: MetricValue;
  consecutiveBad: number;
  consecutiveGood: number;
}

export interface QueueView {
  filtersDue: number;
  filtersActive: number;
  watchesDue: number;
}

export interface OverviewView {
  /** Вікно, яке бекенд **насправді** порахував, — може відрізнятися від запитаного. */
  windowHours: number;
  windowStart: string;
  windowEnd: string;
  polling: PollingView;
  /** `null` — вердикту ще (чи вже) немає. Це не помилка й не «все погано». */
  health: HealthView | null;
  /** Чи вердикт протух: `true` означає, що `health` описує минуле. */
  healthStale: boolean | null;
  olx: OlxView;
  queue: QueueView;
}

function toPollingView(polling: PollingOverviewRead): PollingView {
  return {
    total: polling.total,
    ok: polling.ok,
    failed: polling.failed,
    skipped: polling.skipped,
    locked: polling.locked,
    busy: polling.busy,
    skippedBackoff: polling.skipped_backoff,
    // Три поля нижче порожніють разом: за вікно не було жодного походу, тож
    // ні частки, ні перцентилів рахувати немає з чого.
    successRate: metric(polling.success_rate, NO_POLLS_IN_WINDOW),
    requests: polling.requests,
    blocked: polling.blocked,
    retries: polling.retries,
    durationP50Ms: metric(polling.duration_p50_ms, NO_POLLS_IN_WINDOW),
    durationP95Ms: metric(polling.duration_p95_ms, NO_POLLS_IN_WINDOW),
  };
}

function toOlxView(olx: OlxOverviewRead): OlxView {
  return {
    // `slots_total` з конфіга, а не з Redis, — відоме навіть коли решта мовчить.
    slotsTotal: olx.slots_total,
    slotsBusy: metric(olx.slots_busy, REDIS_UNAVAILABLE),
    slotsFree: metric(olx.slots_free, REDIS_UNAVAILABLE),
    activePolls: metric(olx.active_polls, REDIS_UNAVAILABLE),
    filtersBackedOff: metric(olx.filters_backed_off, REDIS_UNAVAILABLE),
  };
}

function toHealthView(health: PollHealthRead): HealthView {
  return {
    state: health.state,
    verdict: health.verdict,
    checkedAt: health.checked_at,
    changedAt: health.changed_at,
    windowMinutes: health.window_minutes,
    total: health.total,
    ok: health.ok,
    successRate: metric(health.success_rate, NO_POLLS_IN_WINDOW),
    consecutiveBad: health.consecutive_bad,
    consecutiveGood: health.consecutive_good,
  };
}

function toQueueView(queue: QueueOverviewRead): QueueView {
  return {
    filtersDue: queue.filters_due,
    filtersActive: queue.filters_active,
    watchesDue: queue.watches_due,
  };
}

/** Відповідь API → структура для екрана. */
export function toOverviewView(overview: AdminOverviewRead): OverviewView {
  return {
    // Вікно беремо з відповіді, а не з власного запиту: бекенд підтягує значення
    // поза діапазоном до межі, і підпис має називати пораховане, а не бажане.
    windowHours: overview.window_hours,
    windowStart: overview.window_start,
    windowEnd: overview.window_end,
    polling: toPollingView(overview.polling),
    health: overview.health ? toHealthView(overview.health) : null,
    healthStale: overview.health_stale ?? null,
    olx: toOlxView(overview.olx),
    queue: toQueueView(overview.queue),
  };
}
