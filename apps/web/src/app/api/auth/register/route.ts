import { NextResponse } from "next/server";

import { MFA_REQUIRED_CODE, type AuthEndpointResult } from "@/lib/auth/contract";
import { persistMfaChallenge, persistSession, register } from "@/lib/auth/session";
import { registerSchema } from "@/lib/validation/auth";

/**
 * `POST /api/auth/register` — реєстрація і одразу вхід.
 *
 * Бекенд токенів при реєстрації не видає, тому `register()` після успішного
 * створення акаунта сам робить логін: просити щойно введений пароль удруге —
 * зайвий крок, який нічого не дає.
 */
export async function POST(request: Request): Promise<NextResponse<AuthEndpointResult>> {
  const body: unknown = await request.json().catch(() => null);
  const parsed = registerSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { ok: false, code: "validation_error", message: "Перевірте заповнені поля" },
      { status: 400 },
    );
  }

  const result = await register(parsed.data.email, parsed.data.password);
  if ("mfaRequired" in result) {
    // Практично недосяжно: щойно створений акаунт 2FA не має. Гілка існує, бо
    // `register()` всередині робить логін, а той її тепер має — і поводиться
    // вона так само, як у логіні: челендж у власну куку, форму — на екран
    // коду. Вигадувати тут окрему поведінку означало б мати два різні входи.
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
        // Бекенд адресує помилку по email саме так — форма підсвітить потрібне поле.
        fieldErrors:
          result.failure.code === "email_already_registered"
            ? { email: result.failure.message }
            : result.failure.fieldErrors,
      },
      { status: result.failure.status || 502 },
    );
  }

  await persistSession(result.tokens);
  return NextResponse.json({ ok: true });
}
