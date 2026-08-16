import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { NotificationChannelRead } from "@/lib/api/types";

/** Читання каналів сповіщень для рендеру сторінки. Мутації — в `actions.ts`. */

export function listChannels(): Promise<ApiResult<NotificationChannelRead[]>> {
  return apiQuery((client) => client.GET("/channels"));
}

/**
 * Публічний ключ VAPID — те, з чим браузер іде в `pushManager.subscribe()`.
 *
 * Читається під час рендеру сторінки, а не на натискання кнопки: без ключів на
 * сервері підписка неможлива в принципі, і про це чесніше сказати одразу, ніж
 * після кліку.
 *
 * `null` — ключа немає, і причина не розрізняється навмисно: 503
 * `webpush_not_configured` і будь-яка інша невдача запиту однаково означають
 * «підписатися зараз нічим», а порада в обох випадках та сама.
 *
 * Секретом ключ не є: браузер зберігає його разом із підпискою, а приватна
 * половина лишається на сервері.
 */
export async function readWebPushKey(): Promise<string | null> {
  const result = await apiQuery((client) => client.GET("/channels/webpush/key"));
  return result.ok ? result.data.public_key : null;
}
