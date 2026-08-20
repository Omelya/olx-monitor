import { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import { pathId } from "@/lib/dictionaries/server";
import { LISTINGS_PAGE_SIZE, type FilterListingsResult } from "@/lib/filters/listings-contract";

/**
 * `GET /api/filters/{id}/listings?cursor=` — наступна порція стрічки фільтра.
 *
 * **Чому проксі, а не запит у бекенд напряму.** Токен лежить у httpOnly-куці,
 * тобто ходити в наш API може лише серверна частина Next.js. Перша порція
 * приїжджає серверним рендером сторінки, а от наступні просить уже браузер —
 * коли людина догортала до низу. Тому між ними Route Handler, рівно за тією ж
 * схемою, що й довідники: браузер → Next.js (кука) → API (Bearer). Докладніше —
 * у докстрінгу `lib/dictionaries/server.ts`.
 *
 * ⚠️ **`apiMutate`, а не `apiQuery`** — попри те, що це читання. `apiQuery` на
 * 401 кидає `redirect()`, і з `fetch` це виглядає як HTML замість JSON, тобто
 * стрічка ламається незрозумілою помилкою розбору. `apiMutate` у Route
 * Handler-і може писати куки, тож оновлює пару токенів і повторює запит.
 *
 * Курсор передається **як прийшов**: за контрактом він непрозорий, і розбирати
 * його тут нічим і ні для чого. Зіпсований курсор бекенд відсіє сам (422).
 */
export async function GET(
  request: Request,
  { params }: { params: Promise<{ id: string }> },
): Promise<NextResponse<FilterListingsResult>> {
  const filterId = pathId((await params).id);
  if (filterId === null) {
    return NextResponse.json(
      { ok: false, code: "validation_error", message: "Некоректний ідентифікатор" },
      { status: 400 },
    );
  }

  // Порожній `?cursor=` — це «з початку стрічки», а не зіпсований курсор:
  // бекенд відрізняє відсутній параметр від порожнього рядка й на другий
  // відповів би 422. Свій клієнт такого не шле, але руками набраний URL — так.
  const cursor = new URL(request.url).searchParams.get("cursor") || undefined;
  const result = await apiMutate((client) =>
    client.GET("/filters/{filter_id}/listings", {
      params: {
        path: { filter_id: filterId },
        query: { cursor, limit: LISTINGS_PAGE_SIZE },
      },
    }),
  );

  if (!result.ok) {
    return NextResponse.json(
      { ok: false, code: result.failure.code, message: result.failure.message },
      // `status || 502`: нульовий статус означає, що до бекенду не достукалися.
      { status: result.failure.status || 502 },
    );
  }
  return NextResponse.json({
    ok: true,
    items: result.data.items,
    nextCursor: result.data.next_cursor ?? null,
  });
}
