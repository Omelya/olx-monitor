"use server";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import { persistSession } from "@/lib/auth/session";

/**
 * Дії над власним обліковим записом.
 *
 * Зміна пароля — єдина дія, яка **обов'язково** має записати куки: бекенд
 * гасить усі токени, видані до неї (і access, і refresh), а замість них
 * повертає нову пару. Не зберегти її означало б розлогінити людину на її ж
 * пристрої одразу після того, як вона успішно змінила пароль.
 *
 * Тому це Server Action, а не звичайний запит із клієнта: писати куки Next.js
 * дозволяє тільки тут і в Route Handler-ах.
 */

export type PasswordChangeResult =
  { ok: true } | { ok: false; code: string; message: string; field?: PasswordChangeField };

/** Поле форми, під яким показати помилку (решта йде загальним текстом угорі). */
export type PasswordChangeField = "currentPassword" | "newPassword";

function toFailure(failure: ApiFailure): PasswordChangeResult {
  // Невірний поточний пароль — це помилка конкретного поля, а не форми:
  // людині треба виправити саме верхній інпут, і підсвітити слід його.
  if (failure.code === "invalid_current_password") {
    return { ok: false, code: failure.code, message: failure.message, field: "currentPassword" };
  }
  // Бекенд адресує поля своїми іменами (`new_password`) — перекладаємо в наші.
  const newPasswordError = failure.fieldErrors["new_password"];
  if (newPasswordError) {
    return { ok: false, code: failure.code, message: newPasswordError, field: "newPassword" };
  }
  return { ok: false, code: failure.code, message: failure.message };
}

export async function changePasswordAction(
  currentPassword: string,
  newPassword: string,
): Promise<PasswordChangeResult> {
  const result = await apiMutate((client) =>
    client.POST("/me/password", {
      body: { current_password: currentPassword, new_password: newPassword },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }

  // Пара з відповіді — єдині токени, які ще працюють: усі попередні бекенд
  // щойно зробив недійсними, включно з тим, яким зроблено цей запит.
  await persistSession(result.data);
  return { ok: true };
}
