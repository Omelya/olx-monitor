import { NextResponse } from "next/server";

import type { AuthEndpointResult } from "@/lib/auth/contract";
import { dropMfaChallenge, loginMfa, persistSession, readMfaChallenge } from "@/lib/auth/session";
import { mfaCodeSchema } from "@/lib/validation/mfa";

/**
 * `POST /api/auth/login/mfa` — другий крок входу.
 *
 * Челендж-токен береться **з куки, а не з тіла запиту**: у тіло його поклав би
 * клієнт, а клієнт його не бачить взагалі (кука `httpOnly`) — і це саме те,
 * чого ми хочемо. Форма надсилає сюди рівно те, що знає людина, — код.
 *
 * 🔴 **Челендж стирається в усіх випадках, крім одного — коли код невірний.**
 * Успіх його вичерпав; протермінований чи чужий (401 з причиною, відмінною
 * від `invalid_mfa_code`) уже нічого не відкриє, і лишати його означало б
 * тримати людину на екрані, який відповідає помилкою на будь-який
 * правильний код. А от невірний код — це просто одрук: другий фактор тоді
 * лишається на місці, і наступна спроба працює. Так само поводиться й бекенд:
 * `POST /auth/login/mfa` челендж не гасить.
 */
export async function POST(request: Request): Promise<NextResponse<AuthEndpointResult>> {
  const challenge = await readMfaChallenge();
  if (!challenge) {
    // Кука померла разом із токеном (її `maxAge` — це `expires_in`) або її
    // ніхто не ставив. Обидва випадки для людини означають одне: вхід треба
    // починати з пароля, бо доводити другий фактор більше нічим.
    return NextResponse.json(
      {
        ok: false,
        code: "mfa_challenge_expired",
        message: "Час на введення коду вичерпано. Увійдіть ще раз.",
      },
      { status: 401 },
    );
  }

  const body: unknown = await request.json().catch(() => null);
  const parsed = mfaCodeSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { ok: false, code: "validation_error", message: "Введіть код" },
      { status: 400 },
    );
  }

  const result = await loginMfa(challenge, parsed.data.code);
  if (!result.ok) {
    if (result.failure.code !== "invalid_mfa_code") {
      await dropMfaChallenge();
    }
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

  // Порядок важливий: спершу гасимо челендж, потім кладемо сесію. Обидва
  // записи йдуть в одну відповідь, тож у браузер поїде і стерта кука
  // челенджа, і свіжі токени — недороблена сесія не має пережити дороблену.
  await dropMfaChallenge();
  await persistSession(result.tokens);
  return NextResponse.json({ ok: true });
}
