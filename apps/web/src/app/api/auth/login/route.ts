import { NextResponse } from "next/server";

import { MFA_REQUIRED_CODE, type AuthEndpointResult } from "@/lib/auth/contract";
import { dropMfaChallenge, login, persistMfaChallenge, persistSession } from "@/lib/auth/session";
import { loginSchema } from "@/lib/validation/auth";

/**
 * `POST /api/auth/login` — вхід.
 *
 * Форма надсилає email і пароль сюди, а не напряму в бекенд: тільки Route
 * Handler може покласти токени в httpOnly-куку. Назовні повертається сам факт
 * успіху — жодного токена в тілі відповіді.
 *
 * Виходів три, бо стільки їх у бекенда: сесія, відмова і **челендж другого
 * фактора**. Останній не є ні успіхом, ні помилкою: пароль зійшовся, але
 * сесії ще немає. Форма впізнає його за кодом `mfa_required` і веде людину на
 * екран уведення коду.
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
    // 🔴 Челендж лягає у **власну** куку, а не в ту, де живе access-токен:
    // воротар перевіряє лише підпис і строк, тож у сесійній куці цей токен
    // пустив би людину в застосунок без другого кроку (див.
    // `MFA_CHALLENGE_COOKIE`). У тілі відповіді його немає з тієї ж причини,
    // з якої тут немає токенів, — до httpOnly-куки JS не дістається.
    await persistMfaChallenge(result.mfaToken, result.expiresIn);
    return NextResponse.json({
      ok: false,
      code: MFA_REQUIRED_CODE,
      message: "Потрібен код двофакторної автентифікації",
    });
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

  // Вхід без 2FA завершено — челендж, якщо він лишився від попередньої
  // недоведеної спроби, стираємо: інакше екран коду ще жив би своїм життям.
  await dropMfaChallenge();
  await persistSession(result.tokens);
  return NextResponse.json({ ok: true });
}
