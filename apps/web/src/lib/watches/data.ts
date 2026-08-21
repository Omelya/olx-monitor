import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { WatchRead } from "@/lib/api/types";

/** Читання стежень для рендеру сторінки. Мутації — в `actions.ts`. */

/**
 * Усі стеження власника, найновіші згори.
 *
 * Другого запиту на оголошення не потрібно: зріз (заголовок, ціна, фото,
 * стан) приїжджає вкладеним у `WatchRead.listing` — саме заради цього він там
 * і лежить. Пагінації в API немає навмисно: кількість обмежена лімітом
 * активних стежень.
 */
export function listWatches(): Promise<ApiResult<WatchRead[]>> {
  return apiQuery((client) => client.GET("/watches"));
}
