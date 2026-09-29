import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { NotificationListingPage, NotificationPage } from "@/lib/api/types";

import { EVENTS_PAGE_SIZE, PAGE_SIZE, type HistoryQuery } from "./params";

/** Читання історії сповіщень для рендеру сторінки. Змінювати її ззовні нічим. */

/**
 * Список історії — рядок на **оголошення**, а не на подію.
 *
 * `limit` тут рахує оголошення: двадцять карток, скільки б подій за кожною не
 * стояло. Скільки саме — каже `events_total` у самому рядку, і за ним же
 * малюється посилання на повну історію.
 */
export function listNotifications(
  query: HistoryQuery,
): Promise<ApiResult<NotificationListingPage>> {
  return apiQuery((client) =>
    client.GET("/notifications", {
      params: {
        query: {
          filter_id: query.filterId ?? undefined,
          type: query.type ?? undefined,
          listing_status: query.listingStatus ?? undefined,
          listing_type: query.listingType ?? undefined,
          changed: query.changed ?? undefined,
          delivery_status: query.deliveryStatus ?? undefined,
          limit: PAGE_SIZE,
          offset: query.offset,
        },
      },
    }),
  );
}

/**
 * Повна історія одного оголошення — рядок на подію, найновіші згори.
 *
 * Фільтрів тут немає навмисно, і це не спрощення: людина відкрила сторінку,
 * щоб побачити **все**, що з оголошенням відбувалося. Звужувати вибірку, яку
 * вона щойно розгорнула, було б протилежним до наміру.
 *
 * Чуже або неіснуюче оголошення бекенд віддає як 404 — однаково, щоб перебором
 * id не можна було скласти каталог чужої історії. Сторінка перетворює це на
 * `notFound()`, не намагаючись розрізнити випадки.
 */
export function listListingNotifications(
  listingId: number,
  offset = 0,
): Promise<ApiResult<NotificationPage>> {
  return apiQuery((client) =>
    client.GET("/notifications/listings/{listing_id}", {
      params: {
        path: { listing_id: listingId },
        query: { limit: EVENTS_PAGE_SIZE, offset },
      },
    }),
  );
}
