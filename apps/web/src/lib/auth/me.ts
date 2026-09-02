import "server-only";

import { cache } from "react";

import { apiQuery } from "@/lib/api/server";
import { DEFAULT_LIST_VIEW, type ListView, toListView } from "@/lib/listings/view";

/** Профіль поточного користувача в тому обсязі, який потрібен інтерфейсу. */
export interface AccountProfile {
  email: string;
  /** Коли підтверджено пошту акаунта (ISO, UTC). `null` — не підтверджено. */
  emailVerifiedAt: string | null;
  /** Яким виглядом показувати списки оголошень — вибір людини з профілю. */
  listView: ListView;
}

/**
 * Профіль поточного користувача — те, що віддає `GET /me`.
 *
 * Обгорнуто в `cache()` навмисно: `/me` потрібен і каркасу авторизованої
 * частини (показати, під ким зайшли), і сторінкам, які підставляють пошту
 * акаунта у форми, і кожній сторінці зі створенням — щоб знати, чи не впреться
 * людина в гейт. Layout і page рендеряться в одному запиті, тож без кешу це
 * були б кілька однакових обертів до API на кожне відкриття. Кеш живе рівно
 * один запит — «під ким зайшли» не можна тримати між користувачами.
 */
export const readMe = cache(async (): Promise<AccountProfile | null> => {
  const result = await apiQuery((client) => client.GET("/me"));
  return result.ok
    ? {
        email: result.data.email,
        emailVerifiedAt: result.data.email_verified_at ?? null,
        listView: toListView(result.data.list_view),
      }
    : null;
});

/** Пошта акаунта або `undefined`, якщо профіль не прочитався. */
export async function readAccountEmail(): Promise<string | undefined> {
  return (await readMe())?.email;
}

/**
 * Чи підтверджена пошта акаунта — той самий стан, на якому стоїть гейт
 * створення на бекенді (`403 email_not_verified`).
 *
 * Непрочитаний профіль вважаємо **підтвердженим**. Це не оптимізм, а вибір
 * меншого зла: UI тут не є межею безпеки (створення все одно перевіряє
 * бекенд), а показати врізку «підтвердіть пошту» людині, у якої вона давно
 * підтверджена, лише тому що `/me` не відповів, — значить збрехати їй про стан
 * її ж акаунта.
 */
export async function isEmailVerified(): Promise<boolean> {
  const profile = await readMe();
  return profile === null || profile.emailVerifiedAt !== null;
}

/**
 * Вигляд списку оголошень, обраний цією людиною.
 *
 * Непрочитаний профіль — дефолтний вигляд, а не помилка: список оголошень
 * важливіший за налаштування того, як він виглядає, і показати його рядками
 * незрівнянно краще, ніж не показати взагалі.
 */
export async function readListView(): Promise<ListView> {
  return (await readMe())?.listView ?? DEFAULT_LIST_VIEW;
}
