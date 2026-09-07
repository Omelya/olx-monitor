"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import type { PlanName, UserRole } from "@/lib/api/types";
import { ADMIN_AUDIT_ROUTE, ADMIN_USERS_ROUTE, adminUserRoute } from "@/lib/routes";

import { refusalCopy } from "./refusals";
import {
  isReasonValid,
  toApiReason,
  type AdminActionFailure,
  type AdminActionResult,
} from "./users-contract";

/**
 * Дії над чужим акаунтом: блокування, полиця, роль.
 *
 * 🔴 **Кожна з них незворотна в тому сенсі, що лишає слід у журналі назавжди.**
 * Запис у `admin_audit_log` іде в ту саму транзакцію, що й сама зміна, тож
 * «тихо спробувати» тут неможливо — і саме тому причина не є формальністю.
 *
 * 🔴 **Гейт ролі тут не дублюється, і це свідомо.** Модератор не бачить кнопок
 * полиці й ролі взагалі (див. `components/admin/user-actions.tsx`), а якби
 * дійшов сюди в обхід — бекенд відповість `403 superadmin_required`, який ми
 * покажемо текстом. Власна перевірка на цьому боці була б **другою правдою про
 * права**: розійшовшись із бекендом, вона або відмовляла б там, де сервер
 * дозволяє, або створювала б ілюзію дозволу. Правда про права одна, і вона на
 * сервері.
 *
 * ⚠️ **Причина перевіряється й тут теж**, хоч її вже перевірив діалог. Server
 * Action — це HTTP-ендпоїнт: клієнтська перевірка лише економить круговий
 * рейс, а не боронить нічого.
 */

function toFailure(failure: ApiFailure): AdminActionFailure {
  const copy = refusalCopy(failure);
  return { ok: false, code: failure.code, message: copy.message, hint: copy.hint };
}

/**
 * Порожня причина там, де вона обов'язкова, — відмова **без походу в API**.
 *
 * Код `reason_required` наш, а не бекендівський: сервер на це відповідає
 * `422 validation_error` з деталлю по полю, і перекладати його назад у «причина
 * обов'язкова» довелося б однаково. Дешевша перевірка йде першою — той самий
 * порядок, що в схемі `BlockRequest` на бекенді.
 */
function missingReason(): AdminActionFailure {
  return {
    ok: false,
    code: "reason_required",
    message: "Без причини дію не виконати",
    hint: "Причина потрапляє в журнал і лишається там назавжди — саме за нею колись з'ясують, чому це сталося. Зокрема сама людина, якої дія стосується.",
  };
}

/**
 * Перемалювати все, чого торкнулася дія.
 *
 * Три адреси, а не одна: змінений акаунт видно й у переліку (там стоїть його
 * роль, полиця й позначка блокування), і в загальному журналі — до якого
 * щойно додався рядок.
 */
function revalidateAdmin(userId: number): void {
  revalidatePath(adminUserRoute(userId));
  revalidatePath(ADMIN_USERS_ROUTE);
  revalidatePath(ADMIN_AUDIT_ROUTE);
}

/**
 * `POST /admin/users/{id}/block` — відібрати доступ.
 *
 * Причина **обов'язкова**: без неї бекенд відповідає `422`, і це не примха
 * схеми — запис у журналі без причини не відповідає на єдине питання, заради
 * якого його колись прочитають.
 */
export async function blockUserAction(userId: number, reason: string): Promise<AdminActionResult> {
  if (!isReasonValid(reason)) {
    return missingReason();
  }
  const result = await apiMutate((client) =>
    client.POST("/admin/users/{user_id}/block", {
      params: { path: { user_id: userId } },
      // `trim()` не косметика: причину з самих пробілів однаково зріже
      // `_clean_reason()` на бекенді, і 422 прийшов би після того, як людина
      // вже натиснула кнопку.
      body: { reason: reason.trim() },
    }),
  );
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateAdmin(userId);
  return { ok: true };
}

/**
 * `POST /admin/users/{id}/unblock` — повернути доступ.
 *
 * Причина тут **необов'язкова**, і асиметрія навмисна: блокування відбирає
 * доступ і мусить бути пояснене, а розблокування повертає стан за
 * замовчуванням. Вимагати пояснення там, де його нема з чого писати, —
 * найкоротший шлях до причин виду «.» у кожному рядку журналу.
 */
export async function unblockUserAction(
  userId: number,
  reason: string,
): Promise<AdminActionResult> {
  const result = await apiMutate((client) =>
    client.POST("/admin/users/{user_id}/unblock", {
      params: { path: { user_id: userId } },
      // Порожня причина їде як `undefined`, а не `""`: бекенд відрізняє «не
      // передали» від «передали порожню», і друге — це 422.
      body: { reason: toApiReason(reason) },
    }),
  );
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateAdmin(userId);
  return { ok: true };
}

/**
 * `POST /admin/users/{id}/plan` — виставити полицю. **Тільки суперадмін.**
 *
 * ⚠️ Ліміти не застосовуються заднім числом: переведення на вужчу полицю
 * нічого не вимикає й не видаляє. У людини з 15 фільтрами всі 15 лишаються
 * робочими, просто наступний вона вже не створить. Про це має сказати діалог.
 */
export async function setUserPlanAction(
  userId: number,
  plan: PlanName,
  reason: string,
): Promise<AdminActionResult> {
  const result = await apiMutate((client) =>
    client.POST("/admin/users/{user_id}/plan", {
      params: { path: { user_id: userId } },
      body: { plan, reason: toApiReason(reason) },
    }),
  );
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateAdmin(userId);
  return { ok: true };
}

/**
 * `POST /admin/users/{id}/role` — видати роль. **Тільки суперадмін.**
 *
 * Причина **обов'язкова**: видачу прав читають у зворотному порядку — «хто
 * зробив цю людину модератором і навіщо», — і порожній рядок на це не
 * відповідає.
 */
export async function setUserRoleAction(
  userId: number,
  role: UserRole,
  reason: string,
): Promise<AdminActionResult> {
  if (!isReasonValid(reason)) {
    return missingReason();
  }
  const result = await apiMutate((client) =>
    client.POST("/admin/users/{user_id}/role", {
      params: { path: { user_id: userId } },
      body: { role, reason: reason.trim() },
    }),
  );
  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateAdmin(userId);
  return { ok: true };
}
