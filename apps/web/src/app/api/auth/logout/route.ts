import { NextResponse } from "next/server";

import type { AuthEndpointResult } from "@/lib/auth/contract";
import { dropSession, readSession, revokeSession } from "@/lib/auth/session";

/**
 * `POST /api/auth/logout` — вихід.
 *
 * Спершу гасимо токени на бекенді (щоб украдений access не дожив свої 15
 * хвилин), потім стираємо куки. Якщо бекенд недоступний — куки все одно
 * стираємо: локально користувач вийшов, а токени помруть за власним `exp`.
 */
export async function POST(): Promise<NextResponse<AuthEndpointResult>> {
  const session = await readSession();
  await revokeSession(session);
  await dropSession();
  return NextResponse.json({ ok: true });
}
