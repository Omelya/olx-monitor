"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate, apiPublic } from "@/lib/api/server";
import { dropSession, persistSession } from "@/lib/auth/session";
import { CHANNELS_ROUTE, FILTERS_ROUTE, SETTINGS_ROUTE } from "@/lib/routes";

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
 *
 * Підтвердження пошти акаунта — теж тут, і друга його половина
 * (`confirmAccountEmailAction`) ходить в API **без токена** (`apiPublic`): її
 * викликає публічна сторінка за посиланням із листа, де сесії немає.
 *
 * Видалення акаунта — друга дія, яка зобов'язана чіпати куки, тільки в інший
 * бік: після нього токенів, які ще працюють, не існує взагалі, і лишати їх у
 * браузері означало б показувати людині кабінет, який на кожен запит
 * відповідає 401.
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

export type AccountDeleteResult =
  { ok: true } | { ok: false; code: string; message: string; field?: "currentPassword" };

/**
 * Видалити власний обліковий запис.
 *
 * Видалення м'яке: акаунт одразу перестає працювати (токени мертві, фільтри не
 * опитуються, сповіщення не йдуть), але дані лишаються ще два тижні — стільки
 * його можна повернути входом.
 *
 * Точну межу (`restore_until`) бекенд у відповіді повертає, але клієнт її не
 * бере: наступний екран — форма входу, а там ця дата приходить від бекенда ще
 * раз, у відповіді на спробу ввійти, і вже точно свіжа. Тягнути її туди
 * параметром URL означало б показувати людині дату, яку намалював клієнт.
 *
 * Куки стираються **тут**, а не в компоненті: токени, якими зроблено цей
 * запит, уже недійсні, і будь-який наступний перехід із ними закінчився б
 * редіректом «сесія завершилася» — тобто помилкою замість підтвердження, що
 * все спрацювало.
 */
export async function deleteAccountAction(currentPassword: string): Promise<AccountDeleteResult> {
  const result = await apiMutate((client) =>
    client.DELETE("/me", { body: { current_password: currentPassword } }),
  );

  if (!result.ok) {
    // Невірний пароль — помилка конкретного поля діалогу, а не всієї сторінки.
    if (result.failure.code === "invalid_current_password") {
      return {
        ok: false,
        code: result.failure.code,
        message: result.failure.message,
        field: "currentPassword",
      };
    }
    return { ok: false, code: result.failure.code, message: result.failure.message };
  }

  await dropSession();
  return { ok: true };
}

export type EmailVerificationResult =
  { ok: true; email: string } | { ok: false; code: string; message: string };

export type AccountEmailConfirmResult =
  | { ok: true; email: string; channelConnected: boolean }
  | { ok: false; code: string; message: string };

function toSimpleFailure(failure: ApiFailure): { ok: false; code: string; message: string } {
  return { ok: false, code: failure.code, message: failure.message };
}

/**
 * Надіслати лист підтвердження пошти акаунта ще раз.
 *
 * Той самий лист іде сам при реєстрації — ця дія потрібна, коли він не дійшов,
 * згорів або людина зареєструвалася ще до появи підтвердження в сервісі.
 * Частіше ніж раз на хвилину бекенд відповідає `email_confirmation_throttled`.
 */
export async function sendEmailVerificationAction(): Promise<EmailVerificationResult> {
  const result = await apiMutate((client) => client.POST("/me/email/verification"));

  if (!result.ok) {
    return toSimpleFailure(result.failure);
  }
  return { ok: true, email: result.data.email };
}

/**
 * Підтвердити пошту акаунта кодом із листа.
 *
 * Без токена: сторінку відкривають із поштового клієнта на телефоні, де сесії
 * немає, і єдиний доказ, хто ти, — сам код.
 */
export async function confirmAccountEmailAction(token: string): Promise<AccountEmailConfirmResult> {
  const result = await apiPublic((client) =>
    client.POST("/auth/email/confirm", { body: { token } }),
  );

  if (!result.ok) {
    return toSimpleFailure(result.failure);
  }
  // Гейт щойно знято, а разом із ним міг увімкнутися канал пошти: сторінки, які
  // показують стан, треба перемалювати — якщо людина підтверджувала в тому ж
  // браузері, де залогінена.
  revalidatePath(SETTINGS_ROUTE);
  revalidatePath(FILTERS_ROUTE);
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true, email: result.data.email, channelConnected: result.data.channel_connected };
}
