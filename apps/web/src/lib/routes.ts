/** Маршрути застосунку в одному місці — щоб редіректи не розповзалися рядками. */

export const LOGIN_ROUTE = "/login";
export const REGISTER_ROUTE = "/register";
export const FILTERS_ROUTE = "/filters";
export const NEW_FILTER_ROUTE = "/filters/new";
export const CHANNELS_ROUTE = "/channels";
export const HISTORY_ROUTE = "/history";

/** Куди йде авторизований користувач за замовчуванням. */
export const DEFAULT_AUTHED_ROUTE = FILTERS_ROUTE;

/** Маршрути тільки для неавторизованих: авторизованого звідси відкидає middleware. */
export const GUEST_ROUTES = [LOGIN_ROUTE, REGISTER_ROUTE] as const;

export function filterRoute(id: number): string {
  return `${FILTERS_ROUTE}/${id}`;
}

/**
 * Перевірка адреси з `?next=` перед редіректом.
 *
 * Пропускаємо тільки шлях у межах свого сайту. Без цієї перевірки
 * `?next=//evil.example` перетворився б на відкритий редірект: браузер
 * трактує `//host` як абсолютний URL.
 */
export function safeNextPath(value: string | null | undefined): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) {
    return null;
  }
  return value;
}
