import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { NotificationChannelRead } from "@/lib/api/types";

/** Читання каналів сповіщень для рендеру сторінки. Мутації — в `actions.ts`. */

export function listChannels(): Promise<ApiResult<NotificationChannelRead[]>> {
  return apiQuery((client) => client.GET("/channels"));
}
