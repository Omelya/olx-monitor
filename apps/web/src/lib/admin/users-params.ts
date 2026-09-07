/**
 * Стан списку користувачів живе в адресному рядку, а не в React-стані.
 *
 * Той самий підхід, що в `lib/notifications/params.ts`, і з тих самих причин:
 * сторінка лишається серверною, фільтри — звичайні посилання, а «глянь на цей
 * зріз» пересилається одним URL. Імена параметрів збігаються з іменами в API,
 * тож адреса сторінки читається як опис запиту.
 *
 * ⚠️ Усе, що приходить із `searchParams`, — це ввід стороннього. Кожне
 * значення звіряється з переліком і мовчки відкидається, якщо не підходить:
 * `?role=; drop table` має дати повний список, а не 422 від бекенда.
 */

import type { PlanName, UserRole } from "@/lib/api/types";
import { ADMIN_USERS_ROUTE } from "@/lib/routes";

/** Скільки акаунтів на сторінці. Рядок таблиці низький, тож двадцять — не тісно. */
export const USERS_PAGE_SIZE = 20;

/** Кого показувати за ознакою «чи не заблокований». */
export type ActivityFilter = "active" | "blocked";

export interface UsersQuery {
  /** Підрядок пошти, нечутливий до регістру. Порожній рядок — це «не шукаємо». */
  email: string;
  role: UserRole | null;
  plan: PlanName | null;
  activity: ActivityFilter | null;
  offset: number;
}

export type SearchParams = Record<string, string | string[] | undefined>;

/**
 * Перелік дозволених значень із **повного** словника по об'єднанню.
 *
 * 🔴 `Record<T, true>`, а не `as const satisfies T[]`. `satisfies` перевіряє
 * лише те, що кожен елемент **належить** об'єднанню, і мовчить про
 * пропущеного члена: нова роль на бекенді проїхала б повз збірку, а фільтр за
 * нею тихо не працював би. У `lib/notifications/params.ts` через це вже
 * випадали `archived` і `cheap_price` — повторювати ту саму помилку в
 * переліку **ролей** означало б мовчки не показувати частину адміністрації.
 */
function allOf<T extends string>(members: Record<T, true>): readonly T[] {
  return Object.keys(members) as T[];
}

const ROLES = allOf<UserRole>({ user: true, moderator: true, superadmin: true });
const PLANS = allOf<PlanName>({ free: true, paid: true });
const ACTIVITIES = allOf<ActivityFilter>({ active: true, blocked: true });

export const EMPTY_USERS_QUERY: UsersQuery = {
  email: "",
  role: null,
  plan: null,
  activity: null,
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

function nonNegativeInt(value: string | string[] | undefined): number {
  const candidate = first(value);
  if (candidate === null || !/^\d+$/.test(candidate)) {
    return 0;
  }
  const parsed = Number(candidate);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : 0;
}

export function parseUsersQuery(params: SearchParams): UsersQuery {
  return {
    // `trim()` тут, а не на бекенді: пошта з пробілом по краях у полі пошуку —
    // це наслідок копіювання зі звернення, а не намір шукати пробіл.
    email: (first(params.email) ?? "").trim(),
    role: oneOf(params.role, ROLES),
    plan: oneOf(params.plan, PLANS),
    activity: oneOf(params.activity, ACTIVITIES),
    // Зсув округлюємо донизу до цілої сторінки: інакше «далі» з кривого
    // `?offset=7` тасувало б рядки між сторінками.
    offset: Math.floor(nonNegativeInt(params.offset) / USERS_PAGE_SIZE) * USERS_PAGE_SIZE,
  };
}

/** Запит → адреса сторінки. Порожні значення в URL не потрапляють. */
export function usersHref(query: UsersQuery): string {
  const params = new URLSearchParams();
  if (query.email !== "") {
    params.set("email", query.email);
  }
  if (query.role !== null) {
    params.set("role", query.role);
  }
  if (query.plan !== null) {
    params.set("plan", query.plan);
  }
  if (query.activity !== null) {
    params.set("activity", query.activity);
  }
  if (query.offset > 0) {
    params.set("offset", String(query.offset));
  }
  const search = params.toString();
  return search ? `${ADMIN_USERS_ROUTE}?${search}` : ADMIN_USERS_ROUTE;
}

/** Та сама вибірка, інша сторінка. Від'ємний зсув затискається до нуля. */
export function usersPageHref(query: UsersQuery, offset: number): string {
  return usersHref({ ...query, offset: Math.max(0, offset) });
}

/**
 * Зміна фільтра **скидає зсув**: сторінка 5 у новій вибірці — це майже завжди
 * порожнеча, і людина вирішить, що фільтр нічого не знайшов.
 */
export function usersFilterHref(query: UsersQuery, patch: Partial<UsersQuery>): string {
  return usersHref({ ...query, ...patch, offset: 0 });
}

/** Чи звужена вибірка хоч чимось — від цього залежить текст порожнього стану. */
export function isUsersNarrowed(query: UsersQuery): boolean {
  return (
    query.email !== "" || query.role !== null || query.plan !== null || query.activity !== null
  );
}

/**
 * `activity` → `is_active` для API.
 *
 * ⚠️ Тут саме `undefined`, а не `null`, коли фільтр не заданий: `null` у
 * query-параметрі openapi-fetch перетворив би на `is_active=null` у рядку
 * запиту, і бекенд отримав би значення замість відсутності параметра.
 */
export function toIsActive(activity: ActivityFilter | null): boolean | undefined {
  if (activity === null) {
    return undefined;
  }
  return activity === "active";
}
