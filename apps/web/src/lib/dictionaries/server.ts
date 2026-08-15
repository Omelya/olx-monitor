import "server-only";

import { NextResponse } from "next/server";

import type { ApiResult } from "@/lib/api/server";
import type { DictionarySource } from "@/lib/api/types";

import type { DictionaryResult } from "./contract";

/**
 * Спільна обв'язка Route Handler-ів `/api/dictionaries/*`.
 *
 * Чому взагалі проксі всередині проксі. Токен лежить у httpOnly-куці, тобто
 * ходити в наш бекенд може лише серверна частина Next.js. А комбобокси —
 * клієнтські компоненти, і місто вони питають уже після вибору області. Тому
 * між ними Route Handler: браузер → Next.js (кука) → API (Bearer) → OLX.
 *
 * Хендлери викликають `apiMutate`, а не `apiQuery`: перший на 401 оновлює пару
 * токенів і повторює запит, а другий кидає `redirect()` — з fetch-у це
 * виглядало б як незрозумілий HTML замість JSON.
 */
export async function dictionaryResponse<T>(
  result: ApiResult<{ items: T[]; source: DictionarySource }>,
): Promise<NextResponse<DictionaryResult<T>>> {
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
    source: result.data.source,
  });
}

/**
 * Числовий сегмент шляху.
 *
 * Route Handler отримує його рядком, а бекенд чекає ціле додатне число: краще
 * відсіяти сміття тут, ніж отримати 422 з іншого поверху.
 */
export function pathId(raw: string): number | null {
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

export function badRequest(): NextResponse<DictionaryResult<never>> {
  return NextResponse.json(
    { ok: false, code: "validation_error", message: "Некоректний ідентифікатор" },
    { status: 400 },
  );
}
