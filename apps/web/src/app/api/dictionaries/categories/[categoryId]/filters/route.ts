import type { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import type { CategoryFilterRead } from "@/lib/api/types";
import type { DictionaryResult } from "@/lib/dictionaries/contract";
import { badRequest, dictionaryResponse, pathId } from "@/lib/dictionaries/server";

/**
 * `GET /api/dictionaries/categories/{categoryId}/filters` — додаткові поля категорії.
 *
 * Питати треба **кожну категорію окремо**: набір фільтрів накопичується вниз по
 * дереву, але значення в сестринських категоріях різні (у BMW 32 моделі, у Ford —
 * 68). Тому кеш у браузері (`lib/dictionaries/client.ts`) теж на вузол — ключем
 * там служить сам URL.
 *
 * Порожній список — нормальна відповідь: у частини категорій фільтрів немає.
 */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ categoryId: string }> },
): Promise<NextResponse<DictionaryResult<CategoryFilterRead>>> {
  const categoryId = pathId((await params).categoryId);
  if (categoryId === null) {
    return badRequest();
  }
  return dictionaryResponse(
    await apiMutate((client) =>
      client.GET("/dictionaries/categories/{category_id}/filters", {
        params: { path: { category_id: categoryId } },
      }),
    ),
  );
}
