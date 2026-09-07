/**
 * Стан переліку підозрілих в адресному рядку: вікно й сторінка.
 *
 * Модуль чистий — як і решта `lib/admin/*`.
 */

import { ADMIN_SUSPICIOUS_ROUTE } from "@/lib/routes";

export const SUSPICIOUS_PAGE_SIZE = 20;

/**
 * Вікна, які пропонує перемикач.
 *
 * ⚠️ Бекенд приймає будь-яке значення й **підрізає** його стелею
 * (`ANTIFRAUD_MAX_WINDOW_HOURS`, 168 год), а фактичне вікно повертає в
 * `window_hours`. Тому підпис на екрані береться з відповіді, а не з адреси —
 * рівно як у перемикачі дашборда (`components/admin/window-switch.tsx`).
 *
 * 🔴 **Ширше вікно не робить детект кращим.** Усі чотири сигнали — це
 * **сплески**; на тижневому вікні сплеск розмивається у фон. Тому доба стоїть
 * першою й вона ж дефолт, а не «7 днів як найповніше».
 */
export const SUSPICIOUS_WINDOW_OPTIONS = [
  { hours: 24, label: "24 години" },
  { hours: 72, label: "3 дні" },
  { hours: 168, label: "7 днів" },
] as const;

export const DEFAULT_SUSPICIOUS_WINDOW_HOURS = 24;
export const MIN_SUSPICIOUS_WINDOW_HOURS = 1;
export const MAX_SUSPICIOUS_WINDOW_HOURS = 168;

export interface SuspiciousQuery {
  windowHours: number;
  offset: number;
}

export type SearchParams = Record<string, string | string[] | undefined>;

function first(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

/**
 * `?window_hours=` → число, яке не соромно відправити в API.
 *
 * ⚠️ Порожній рядок відсіюється **до** `Number()`: `Number("")` — це `0`, а не
 * `NaN`, тож без цієї перевірки `?window_hours=` (параметр є, значення немає)
 * затиснувся б до нижньої межі й показав годинне вікно замість доби. Та сама
 * пастка, що в `parseWindowHours()` дашборда.
 */
export function parseSuspiciousWindow(raw: string | string[] | undefined): number {
  const value = first(raw);
  if (value === undefined || value.trim() === "") {
    return DEFAULT_SUSPICIOUS_WINDOW_HOURS;
  }
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) {
    return DEFAULT_SUSPICIOUS_WINDOW_HOURS;
  }
  return Math.min(
    MAX_SUSPICIOUS_WINDOW_HOURS,
    Math.max(MIN_SUSPICIOUS_WINDOW_HOURS, Math.trunc(parsed)),
  );
}

export function parseSuspiciousQuery(params: SearchParams): SuspiciousQuery {
  const raw = first(params.offset);
  const offset =
    raw !== undefined && /^\d+$/.test(raw) && Number.isSafeInteger(Number(raw))
      ? Math.floor(Number(raw) / SUSPICIOUS_PAGE_SIZE) * SUSPICIOUS_PAGE_SIZE
      : 0;
  return { windowHours: parseSuspiciousWindow(params.window_hours), offset };
}

/** Адреса переліку. Вікно за замовчуванням в адресу не пишеться. */
export function suspiciousHref(query: SuspiciousQuery): string {
  const params = new URLSearchParams();
  if (query.windowHours !== DEFAULT_SUSPICIOUS_WINDOW_HOURS) {
    params.set("window_hours", String(query.windowHours));
  }
  if (query.offset > 0) {
    params.set("offset", String(query.offset));
  }
  const search = params.toString();
  return search ? `${ADMIN_SUSPICIOUS_ROUTE}?${search}` : ADMIN_SUSPICIOUS_ROUTE;
}

/** Інша сторінка тієї самої вибірки. */
export function suspiciousPageHref(query: SuspiciousQuery, offset: number): string {
  return suspiciousHref({ ...query, offset: Math.max(0, offset) });
}

/** Інше вікно — зсув скидається: у новій вибірці п'ята сторінка майже напевно порожня. */
export function suspiciousWindowHref(hours: number): string {
  return suspiciousHref({ windowHours: hours, offset: 0 });
}
