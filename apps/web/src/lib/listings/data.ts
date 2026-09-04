import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { PriceBenchmarkRead } from "@/lib/api/types";

/** Читання про конкретне оголошення для рендеру сторінки. */

/**
 * Ціна оголошення проти типової для його сегмента.
 *
 * Запит — **на одне оголошення**, і саме тому він живе тут, а не в картці
 * стрічки: стрічка довантажується порціями (`components/filters/listing-feed.tsx`),
 * і значок бенчмарку в кожній картці означав би N запитів на сторінку списку.
 * Пакетного ендпоінта немає, і вигадувати його на клієнті циклом не можна.
 *
 * `apiQuery`, а не `apiMutate`, — свідомо. Це рендер RSC: куки писати не можна,
 * тому оновити токен тут неможливо, і на протухлій сесії правильна поведінка —
 * редірект на `/login`, який `apiQuery` і робить (`lib/api/server.ts`). Борг
 * №37 стосується мутацій, а не цього шляху.
 *
 * Помилку сторінка не показує: бенчмарк — доповнення до ціни, а не сама
 * сторінка історії. Якщо він не приїхав, історія все одно має відкритися.
 */
export function readListingPriceBenchmark(
  listingId: number,
): Promise<ApiResult<PriceBenchmarkRead>> {
  return apiQuery((client) =>
    client.GET("/listings/{listing_id}/price-benchmark", {
      params: { path: { listing_id: listingId } },
    }),
  );
}
