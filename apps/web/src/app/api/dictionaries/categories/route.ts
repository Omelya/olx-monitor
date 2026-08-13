import type { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import type { CategoryRead } from "@/lib/api/types";
import type { DictionaryResult } from "@/lib/dictionaries/contract";
import { dictionaryResponse } from "@/lib/dictionaries/server";

/**
 * `GET /api/dictionaries/categories` — плоске дерево з 2202 вузлів.
 *
 * Це найбільша відповідь у застосунку (~150 КБ), тому в браузері вона живе в
 * пам'яті модуля до перезавантаження сторінки (`lib/dictionaries/client.ts`).
 */
export async function GET(): Promise<NextResponse<DictionaryResult<CategoryRead>>> {
  return dictionaryResponse(await apiMutate((client) => client.GET("/dictionaries/categories")));
}
