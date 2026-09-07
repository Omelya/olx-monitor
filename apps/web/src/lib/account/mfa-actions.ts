"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import { SETTINGS_ROUTE } from "@/lib/routes";

import {
  toMfaStatus,
  type MfaCodesResult,
  type MfaDisableResult,
  type MfaFailure,
  type MfaSetupResult,
  type MfaStatusResult,
} from "./mfa-contract";

/**
 * Дії над власною двофакторною автентифікацією.
 *
 * Окремий файл, а не розділ у `actions.ts`, з тієї ж причини, з якої в бекенді
 * окремий `routes/mfa.py`: у цих п'яти дій є спільна вимога, якої немає більше
 * ніде — **дві з них повертають таємницю, і рівно один раз**. Тримати їх
 * поруч зі зміною пароля означало б розмити цю межу.
 *
 * 🔴 **Секрет і коди відновлення не кешуються й нікуди не revalidate-яться.**
 * `revalidatePath` тут стоїть тільки після дій, що міняють **стан** (увімкнено
 * / вимкнено), і навмисно не після тих, що віддають таємницю: щоб її не
 * підхопив кеш роутера й вона не приїхала вдруге в чужий рендер. Показує її
 * клієнтський компонент із власного стану — і рівно доти, доки людина не
 * закрила екран.
 */

function toFailure(failure: ApiFailure): MfaFailure {
  // Невірний код і невірний пароль — помилки конкретного поля, а не форми:
  // виправляти треба саме той інпут, у який людина щойно щось увела.
  if (failure.code === "invalid_mfa_code") {
    return { ok: false, code: failure.code, message: failure.message, field: "code" };
  }
  if (failure.code === "invalid_current_password") {
    return { ok: false, code: failure.code, message: failure.message, field: "currentPassword" };
  }
  return { ok: false, code: failure.code, message: failure.message };
}

/**
 * `GET /me/mfa` — стан власної 2FA.
 *
 * Читання, але Server Action, а не запит під час рендеру: розділ налаштувань
 * перемальовується після кожної дії (підключили, підтвердили, вимкнули), і
 * тягнути свіжий стан звідти, звідки його вже показують, дешевше, ніж
 * перезавантажувати сторінку заради одного числа.
 */
export async function readMfaStatusAction(): Promise<MfaStatusResult> {
  const result = await apiMutate((client) => client.GET("/me/mfa"));
  if (!result.ok) {
    return toFailure(result.failure);
  }
  return { ok: true, status: toMfaStatus(result.data) };
}

/**
 * `POST /me/mfa/setup` — почати підключення й отримати секрет.
 *
 * 🔴 **Єдина мить, коли секрет покидає сервер.** Повторно бекенд його не
 * віддає ніколи: до підтвердження повторний виклик **перегенерує** секрет
 * (і старий QR перестане працювати), після підтвердження — відповість `409`.
 * Тому клієнт зобов'язаний показати секрет одразу й не викликати цю дію
 * «про всяк випадок» на кожен рендер.
 *
 * 2FA цим ще не вмикається — див. `confirmMfaAction`.
 */
export async function startMfaSetupAction(): Promise<MfaSetupResult> {
  const result = await apiMutate((client) => client.POST("/me/mfa/setup"));
  if (!result.ok) {
    return toFailure(result.failure);
  }
  return {
    ok: true,
    setup: { secret: result.data.secret, provisioningUri: result.data.provisioning_uri },
  };
}

/**
 * `POST /me/mfa/confirm` — підтвердити код, увімкнути 2FA й отримати коди.
 *
 * 🔴 **Відповідь містить коди відновлення, і це єдиний раз, коли вони
 * існують**: у базі лежать самі argon2-хеші. Компонент, який викликає цю дію,
 * зобов'язаний дати людині зберегти їх просто зараз і сказати прямо, що
 * другого разу не буде.
 *
 * ⚠️ Код, яким підтвердили підключення, **витрачений**: на найближчому вході
 * треба буде ввести наступний.
 */
export async function confirmMfaAction(code: string): Promise<MfaCodesResult> {
  const result = await apiMutate((client) => client.POST("/me/mfa/confirm", { body: { code } }));
  if (!result.ok) {
    return toFailure(result.failure);
  }
  // Стан змінився (2FA увімкнена) — сторінка має перемалюватися. Самі коди
  // при цьому в кеш не потрапляють: їх показує клієнтський компонент зі
  // свого стану, а сервер віддає лише `enabled`.
  revalidatePath(SETTINGS_ROUTE);
  return { ok: true, codes: result.data.codes };
}

/**
 * `POST /me/mfa/recovery-codes` — новий список замість старого.
 *
 * Гасить попередній цілком: два робочі списки означали б, що надрукований
 * торік аркуш, який людина вважає заміненим, і далі відкриває акаунт.
 */
export async function regenerateRecoveryCodesAction(): Promise<MfaCodesResult> {
  const result = await apiMutate((client) => client.POST("/me/mfa/recovery-codes"));
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(SETTINGS_ROUTE);
  return { ok: true, codes: result.data.codes };
}

/**
 * `POST /me/mfa/disable` — вимкнути 2FA (з паролем).
 *
 * Пароль обов'язковий, попри те що запит уже автентифікований: інакше
 * викрадений access-токен знімав би другий фактор одним запитом, тобто 2FA
 * захищала б рівно доти, доки її ніхто не пробував вимкнути. Те саме правило,
 * що в зміні пароля й видаленні акаунта.
 *
 * ⚠️ Адміністратору бекенд відмовляє — `403 mfa_required_for_admin`. Це не
 * збій, і показувати його голою помилкою не можна: у людини є чесний вихід
 * (спершу зняти з себе роль), і саме його має назвати інтерфейс.
 */
export async function disableMfaAction(currentPassword: string): Promise<MfaDisableResult> {
  const result = await apiMutate((client) =>
    client.POST("/me/mfa/disable", { body: { current_password: currentPassword } }),
  );
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(SETTINGS_ROUTE);
  return { ok: true };
}
