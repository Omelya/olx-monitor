import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { NotificationPage } from "@/lib/api/types";

import { PAGE_SIZE, type HistoryQuery } from "./params";

/** Читання історії сповіщень для рендеру сторінки. Змінювати її ззовні нічим. */

export function listNotifications(query: HistoryQuery): Promise<ApiResult<NotificationPage>> {
  return apiQuery((client) =>
    client.GET("/notifications", {
      params: {
        query: {
          filter_id: query.filterId ?? undefined,
          type: query.type ?? undefined,
          listing_status: query.listingStatus ?? undefined,
          changed: query.changed ?? undefined,
          delivery_status: query.deliveryStatus ?? undefined,
          limit: PAGE_SIZE,
          offset: query.offset,
        },
      },
    }),
  );
}
