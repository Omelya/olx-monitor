import { NextResponse } from "next/server";

import { mfaStepNotImplemented, type AuthEndpointResult } from "@/lib/auth/contract";
import { login, persistSession } from "@/lib/auth/session";
import { loginSchema } from "@/lib/validation/auth";

/**
 * `POST /api/auth/login` — вхід.
 *
 * Форма надсилає email і пароль сюди, а не напряму в бекенд: тільки Route
 * Handler може покласти токени в httpOnly-куку. Назовні повертається сам факт
 * успіху — жодного токена в тілі відповіді.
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

  const result = await login(parsed.data.email, parsed.data.password);
  if ("mfaRequired" in result) {
    // Другий крок входу ще не має екрана — див. `mfaStepNotImplemented`.
    return NextResponse.json(mfaStepNotImplemented(), { status: 401 });
  }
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
