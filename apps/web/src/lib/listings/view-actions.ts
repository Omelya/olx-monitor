"use server";

import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api/server";
import { type ListView } from "@/lib/listings/view";

/**
 * Зберегти обраний вигляд списку в профіль.
 *
 * Server Action, а не `fetch` із клієнта, з тієї ж причини, що й решта дій
 * тут: токен лежить у httpOnly-куці, і дістати його в браузері нема як
 * (`lib/auth/tokens.ts`). Заразом це дає `revalidatePath` — без нього серверні
 * сторінки віддавали б старий вигляд із кешу, і вибір «повертався» б назад на
 * наступній навігації.
 *
 * ⚠️ Помилку дія **не кидає**, а повертає прапорцем. Перемикач вигляду —
 * найдешевша можлива дія в застосунку: він уже перемалював список локально, і
 * якщо запис у профіль не доїхав, показувати екран помилки означало б зламати
 * взаємодію, яка з погляду людини щойно вдалася. Клієнт лише відкочує локальний
 * стан, коли `ok: false` (`components/listings/view-switch.tsx`).
 */
export async function saveListViewAction(view: ListView): Promise<{ ok: boolean }> {
  const result = await apiMutate((client) =>
    client.PATCH("/me/preferences", { body: { list_view: view } }),
  );

  if (!result.ok) {
    return { ok: false };
  }

  // Вигляд читає кожна сторінка зі списком оголошень, тож оновлюємо весь
  // авторизований каркас, а не один шлях: інакше стрічка фільтра лишалася б у
  // старому вигляді після перемикання в історії.
  revalidatePath("/", "layout");
  return { ok: true };
}
