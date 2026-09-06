"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import type { WatchRead } from "@/lib/api/types";
import { FILTERS_ROUTE, HISTORY_ROUTE, WATCHES_ROUTE } from "@/lib/routes";
import { watchFormSchema, type CheckIntervalPreset } from "@/lib/validation/watch";

/**
 * Мутації стежень. Викликаються з клієнтських компонентів, виконуються на
 * сервері — токен лишається в httpOnly-куці й до браузера не потрапляє.
 *
 * Дані з форми валідуються **тут ще раз**, тією самою zod-схемою, що й у
 * браузері: клієнтська валідація — це зручність, а не захист.
 *
 * ⚠️ Відмова їде до компонента **разом із кодом і `retryAfter`**, а не
 * готовим рядком. Саме код дозволяє сказати «це сторінка пошуку, а не
 * оголошення» замість спільного «не вдалося створити стеження» — переклад
 * коду в текст робить `lib/watches/errors.ts` уже в компоненті, бо від нього
 * залежить не лише текст, а й куди його показати (поле, банер чи врізка).
 */

export interface WatchFailure {
  ok: false;
  status: number;
  code: string;
  message: string;
  fieldErrors: Record<string, string>;
  retryAfter?: number;
}

export type WatchActionResult = { ok: true; watch: WatchRead } | WatchFailure;

export type VoidWatchActionResult = { ok: true } | WatchFailure;

function toFailure(failure: ApiFailure): WatchFailure {
  return {
    ok: false,
    status: failure.status,
    code: failure.code,
    message: failure.message,
    fieldErrors: failure.fieldErrors,
    ...(failure.retryAfter === undefined ? {} : { retryAfter: failure.retryAfter }),
  };
}

/** Помилки zod у той самий формат, що й помилки бекенду. */
function toValidationFailure(issues: { path: PropertyKey[]; message: string }[]): WatchFailure {
  const fieldErrors: Record<string, string> = {};
  for (const issue of issues) {
    const field = issue.path.map(String).join(".");
    if (field) {
      fieldErrors[field] ??= issue.message;
    }
  }
  return {
    ok: false,
    status: 422,
    code: "validation_error",
    message: "Перевірте заповнені поля",
    fieldErrors,
  };
}

export async function createWatchAction(input: unknown): Promise<WatchActionResult> {
  const parsed = watchFormSchema.safeParse(input);
  if (!parsed.success) {
    return toValidationFailure(parsed.error.issues);
  }
  const values = parsed.data;

  const result = await apiMutate((client) =>
    client.POST("/watches", {
      body: {
        url: values.url,
        check_interval_seconds: values.check_interval_seconds,
        notify_price: values.notify_price,
        notify_content: values.notify_content,
        notify_removed: values.notify_removed,
        // Рядком, а не числом: на бекенді це `Decimal`, і поріг порівнюється з
        // ціною — `numeric(14,2)`. `null` означає «порога немає».
        target_price: values.target_price,
      },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(WATCHES_ROUTE);
  return { ok: true, watch: result.data };
}

/**
 * Часткове оновлення стеження.
 *
 * `PATCH`, а не `PUT`: полів шість, усі незалежні, і найчастіша дія —
 * перемкнути один прапорець. Не передане поле лишається як було.
 *
 * ⚠️ Виняток один: `target_price: null` означає **прибрати поріг**, а не «не
 * чіпати» (`WatchUpdate.changes()` на бекенді). Тому форма редагування шле це
 * поле завжди — вона показує його стан цілком.
 *
 * ⚠️ Стеження зі статусом `deleted` приймає **тільки `is_active`**; будь-яке
 * інше поле дає 409 `watch_deleted`. Тому кнопки «Редагувати» в такої картки
 * немає взагалі (`watch-card.tsx`) — вона вела б у гарантовану помилку.
 */
export async function updateWatchAction(
  watchId: number,
  patch: {
    check_interval_seconds?: CheckIntervalPreset;
    notify_price?: boolean;
    notify_content?: boolean;
    notify_removed?: boolean;
    /** `null` тут — **прибрати поріг**; поле відсутнє — лишити як було. */
    target_price?: string | null;
  },
): Promise<WatchActionResult> {
  const result = await apiMutate((client) =>
    client.PATCH("/watches/{watch_id}", {
      params: { path: { watch_id: watchId } },
      body: patch,
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(WATCHES_ROUTE);
  return { ok: true, watch: result.data };
}

/**
 * Призупинити чи відновити перевірки.
 *
 * Окрема дія від `updateWatchAction` навмисно: це єдине, що можна зробити зі
 * стеженням у статусі `deleted`, і тримати її окремо чесніше, ніж покладатися
 * на те, що виклик випадково не принесе зайвого поля.
 */
export async function setWatchActiveAction(
  watchId: number,
  isActive: boolean,
): Promise<WatchActionResult> {
  const result = await apiMutate((client) =>
    client.PATCH("/watches/{watch_id}", {
      params: { path: { watch_id: watchId } },
      body: { is_active: isActive },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(WATCHES_ROUTE);
  return { ok: true, watch: result.data };
}

export async function deleteWatchAction(watchId: number): Promise<VoidWatchActionResult> {
  const result = await apiMutate((client) =>
    client.DELETE("/watches/{watch_id}", { params: { path: { watch_id: watchId } } }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(WATCHES_ROUTE);
  return { ok: true };
}

/**
 * Позначка «обране» на картці оголошення — увімкнути.
 *
 * Заводить стеження за оголошенням, яке в базі **вже є** (`POST
 * /listings/{listing_id}/watch`), а не за посиланням. Форми тут немає взагалі:
 * клік по позначці — один рух, і бекенд бере дефолти (година, усі три
 * сповіщення, без порога). Хто захоче інше — відредагує стеження у `/watches`.
 *
 * ⚠️ **Ревалідуються три маршрути, а не один.** Позначка міняє стан, який
 * видно в трьох місцях одразу: у стрічці фільтра (звідки найчастіше й тиснуть),
 * в історії сповіщень і в самому списку стежень, куди оголошення щойно
 * переїхало. Ревалідація лише `/watches` лишила б стрічку зі старою позначкою
 * рівно до наступного повного перезавантаження — тобто перемикач виглядав би
 * таким, що «іноді не спрацьовує».
 *
 * `filterListingsRoute` тут не годиться: id фільтра дії невідоме, а той самий
 * листинг лежить у стрічках усіх фільтрів, які його знайшли. Тому `/filters` —
 * як `layout`, тобто разом з усіма вкладеними сегментами.
 */
export async function watchListingAction(listingId: number): Promise<WatchActionResult> {
  const result = await apiMutate((client) =>
    client.POST("/listings/{listing_id}/watch", {
      params: { path: { listing_id: listingId } },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateListingViews();
  return { ok: true, watch: result.data };
}

/**
 * Позначка «обране» — зняти.
 *
 * Видаляє стеження за `listing_id` (`DELETE /listings/{listing_id}/watch`), а
 * не за `watch_id`: картка знає, яке це оголошення, і шукати спершу id
 * стеження означало б додати запит заради того самого числа під іншою назвою.
 *
 * 🔴 **Разом зі стеженням зникає його історія сповіщень** — це FK
 * `ON DELETE CASCADE` на бекенді. Тому картка, за якою вже щось приходило,
 * питає підтвердження перед викликом (`favorite-toggle.tsx`); мовчазне зняття
 * позначки виглядало б як скасування, а виявилося б утратою даних.
 */
export async function unwatchListingAction(listingId: number): Promise<VoidWatchActionResult> {
  const result = await apiMutate((client) =>
    client.DELETE("/listings/{listing_id}/watch", {
      params: { path: { listing_id: listingId } },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidateListingViews();
  return { ok: true };
}

/** Три місця, де видно позначку «обране». Один список на обидві дії — щоб не розійшлися. */
function revalidateListingViews(): void {
  revalidatePath(WATCHES_ROUTE);
  revalidatePath(FILTERS_ROUTE, "layout");
  revalidatePath(HISTORY_ROUTE, "layout");
}
