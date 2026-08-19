import "server-only";

import { cache } from "react";

import { apiQuery } from "@/lib/api/server";

/**
 * Профіль поточного користувача — те, що віддає `GET /me`.
 *
 * Обгорнуто в `cache()` навмисно: `/me` потрібен і каркасу авторизованої
 * частини (показати, під ким зайшли), і сторінкам, які підставляють пошту
 * акаунта у форми. Layout і page рендеряться в одному запиті, тож без кешу це
 * були б два однакові оберти до API на кожне відкриття сторінки. Кеш живе
 * рівно один запит — «під ким зайшли» не можна тримати між користувачами.
 */
export const readMe = cache(async (): Promise<{ email: string } | null> => {
  const result = await apiQuery((client) => client.GET("/me"));
  return result.ok ? { email: result.data.email } : null;
});

/** Пошта акаунта або `undefined`, якщо профіль не прочитався. */
export async function readAccountEmail(): Promise<string | undefined> {
  return (await readMe())?.email;
}
