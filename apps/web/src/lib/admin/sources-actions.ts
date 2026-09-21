"use server";

import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api/server";
import { ADMIN_AUDIT_ROUTE, ADMIN_SOURCES_ROUTE } from "@/lib/routes";

import { refusalCopy } from "./refusals";
import type { AdminActionFailure, AdminActionResult } from "./users-contract";

/**
 * Перемикання джерела збору оголошень.
 *
 * 🔴 **Дія міняє поведінку сервісу для всіх, а не стан одного акаунта** — і
 * саме тому вона лишає рядок у журналі адміністративних дій так само, як
 * блокування. Різниця лише в тому, що причина тут необов'язкова: перемикач
 * нікого доступу не позбавляє (розбір — у `app/schemas/sources.py`).
 *
 * 🔴 **Гейт ролі тут не дублюється**, рівно з тієї ж підстави, що в
 * `users-actions.ts`: правда про права одна, і вона на сервері. Модератор
 * бачить перемикач неактивним, а якби дійшов сюди в обхід — бекенд відповів
 * би `403`, який ми покажемо текстом.
 *
 * ⚠️ **Журнал ревалідується разом із самим розділом.** Перемикання — одна з
 * небагатьох дій, які дописують рядок у `admin_audit_log`, і людина, що
 * дивиться журнал у сусідній вкладці, має побачити свій же щойно зроблений
 * запис, а не кеш сторінки.
 */
export async function setSourceEnabledAction(
  source: string,
  enabled: boolean,
): Promise<AdminActionResult> {
  const result = await apiMutate((client) =>
    client.POST("/admin/sources/{source}", {
      params: { path: { source } },
      body: { enabled },
    }),
  );
  if (!result.ok) {
    const copy = refusalCopy(result.failure);
    const failure: AdminActionFailure = {
      ok: false,
      code: result.failure.code,
      message: copy.message,
      hint: copy.hint,
    };
    return failure;
  }
  revalidatePath(ADMIN_SOURCES_ROUTE);
  revalidatePath(ADMIN_AUDIT_ROUTE);
  return { ok: true };
}
