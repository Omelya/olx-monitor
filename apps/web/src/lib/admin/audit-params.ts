/**
 * Стан журналу в адресному рядку — сторінка й нічого більше.
 *
 * Модуль чистий, як і решта `lib/admin/*`, щоб гортання перевіряв
 * `node --test`.
 */

import { ADMIN_AUDIT_ROUTE } from "@/lib/routes";

/**
 * Скільки записів журналу на сторінці.
 *
 * Більше, ніж у списку користувачів: рядок журналу — це один рядок тексту, а
 * не картка з агрегатами, і стрічку читають підряд.
 */
export const AUDIT_PAGE_SIZE = 50;

/**
 * `?offset=` з адреси → зсув, округлений донизу до цілої сторінки.
 *
 * Сміття й від'ємні значення дають нуль, а не помилку: зіпсована адреса — не
 * привід не показати журнал, по якому з'ясовують, хто що зробив.
 */
export function parseAuditOffset(raw: string | string[] | undefined): number {
  const first = Array.isArray(raw) ? raw[0] : raw;
  if (first === undefined || !/^\d+$/.test(first)) {
    return 0;
  }
  const parsed = Number(first);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) {
    return 0;
  }
  return Math.floor(parsed / AUDIT_PAGE_SIZE) * AUDIT_PAGE_SIZE;
}

/** Адреса сторінки журналу. Від'ємний зсув затискається до нуля. */
export function auditPageHref(offset: number): string {
  const safe = Math.max(0, offset);
  return safe === 0 ? ADMIN_AUDIT_ROUTE : `${ADMIN_AUDIT_ROUTE}?offset=${safe}`;
}
