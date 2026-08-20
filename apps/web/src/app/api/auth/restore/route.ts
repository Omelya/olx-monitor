import { NextResponse } from "next/server";

import type { AuthEndpointResult } from "@/lib/auth/contract";
import { persistSession, restoreAccount } from "@/lib/auth/session";
import { loginSchema } from "@/lib/validation/auth";

/**
 * `POST /api/auth/restore` — повернути видалений акаунт.
 *
 * Сюди приходить форма входу після того, як бекенд відповів `account_deleted`:
 * email і пароль у ній уже введені й уже перевірені бекендом, лишається
 * підтвердження людини. Другий крок навмисний — вхід не має воскрешати акаунт
 * мовчки, бо тоді видалення нічого не означало б для того, хто просто ввів
 * старі дані за звичкою.
 *
 * Route Handler, а не запит із браузера, з тієї ж причини, що й `/api/auth/login`:
 * відновлення повертає пару токенів, а покласти її в httpOnly-куку може лише
 * серверна частина Next.js. Назовні йде сам факт успіху.
 */
export async function POST(request: Request): Promise<NextResponse<AuthEndpointResult>> {
  const body: unknown = await request.json().catch(() => null);
  const parsed = loginSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { ok: false, code: "validation_error", message: "Перевірте email і пароль" },
      { status: 400 },
    );
  }

  const result = await restoreAccount(parsed.data.email, parsed.data.password);
  if (!result.ok) {
    return NextResponse.json(
      {
        ok: false,
        code: result.failure.code,
        message: result.failure.message,
        fieldErrors: result.failure.fieldErrors,
      },
      { status: result.failure.status || 502 },
    );
  }

  await persistSession(result.tokens);
  return NextResponse.json({ ok: true });
}
