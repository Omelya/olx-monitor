import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type {
  AdminAuditPage,
  AdminUserCard,
  AdminUserPage,
  SourcesStatus,
  SuspiciousPageRead,
} from "@/lib/api/types";

import { AUDIT_PAGE_SIZE } from "./audit-params";
import { SUSPICIOUS_PAGE_SIZE } from "./suspicious-params";
import { toIsActive, USERS_PAGE_SIZE, type UsersQuery } from "./users-params";

/** Читання адмінських розділів для рендеру сторінок. Мутації — в `users-actions.ts`. */

/**
 * Перелік користувачів із агрегатами.
 *
 * ⚠️ Порожні значення їдуть як `undefined`, а не `null`: openapi-fetch
 * перетворив би `null` на `role=null` у рядку запиту, і бекенд отримав би
 * значення там, де ми мали на увазі відсутність параметра.
 */
export function listUsers(query: UsersQuery): Promise<ApiResult<AdminUserPage>> {
  return apiQuery((client) =>
    client.GET("/admin/users", {
      params: {
        query: {
          email: query.email === "" ? undefined : query.email,
          role: query.role ?? undefined,
          plan: query.plan ?? undefined,
          is_active: toIsActive(query.activity),
          limit: USERS_PAGE_SIZE,
          offset: query.offset,
        },
      },
    }),
  );
}

/**
 * Картка одного акаунта.
 *
 * Неіснуючий `user_id` бекенд віддає як `404` — але **тільки адміністраторові**;
 * усім іншим маршрут відповідає `403 admin_required` незалежно від того, чи
 * такий користувач є. Сторінка розрізняти ці випадки не намагається.
 */
export function readUserCard(userId: number): Promise<ApiResult<AdminUserCard>> {
  return apiQuery((client) =>
    client.GET("/admin/users/{user_id}", { params: { path: { user_id: userId } } }),
  );
}

/**
 * Історія дій **над** цим акаунтом.
 *
 * ⚠️ Це не те саме, що зроблене **ним**: якщо людина сама адміністратор, її
 * власні дії лежать у загальній стрічці `GET /admin/audit`. Дві різні
 * відповіді на два різні питання, і плутати їх у картці не можна.
 */
export function listUserAudit(userId: number, limit: number): Promise<ApiResult<AdminAuditPage>> {
  return apiQuery((client) =>
    client.GET("/admin/users/{user_id}/audit", {
      params: { path: { user_id: userId }, query: { limit, offset: 0 } },
    }),
  );
}

/** Загальна стрічка адміністративних дій. */
export function listAudit(offset: number): Promise<ApiResult<AdminAuditPage>> {
  return apiQuery((client) =>
    client.GET("/admin/audit", { params: { query: { limit: AUDIT_PAGE_SIZE, offset } } }),
  );
}

/** Перелік підозрілих акаунтів за вікном. */
export function listSuspicious(
  windowHours: number,
  offset: number,
): Promise<ApiResult<SuspiciousPageRead>> {
  return apiQuery((client) =>
    client.GET("/admin/suspicious", {
      params: { query: { window_hours: windowHours, limit: SUSPICIOUS_PAGE_SIZE, offset } },
    }),
  );
}

/**
 * Стан джерел збору: що діє зараз і звідки це взялося.
 *
 * Читати може модератор — це той самий клас даних, що дашборд навантаження
 * («що зараз із сервісом»). Перемикає тільки суперадмін, і це вже мутація
 * (`sources-actions.ts`).
 */
export function readSources(): Promise<ApiResult<SourcesStatus>> {
  return apiQuery((client) => client.GET("/admin/sources"));
}
