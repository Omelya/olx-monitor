import type { FilterListingRead } from "@/lib/api/types";

/**
 * Контракт між Route Handler-ом `/api/filters/{id}/listings` і браузером.
 *
 * Окремий файл із тієї ж причини, що й `lib/dictionaries/contract.ts`: його
 * імпортують обидві сторони — серверний хендлер і клієнтський компонент
 * стрічки, — і тримати його в одному з них означало б тягнути `server-only` у
 * бандл або серверний код у клієнтський модуль.
 *
 * Формат навмисно не кидає винятків: обірване з'єднання посеред гортання —
 * очікуваний стан, і стрічка на нього відповідає рядком «спробувати ще», а не
 * аварійним екраном. Уже показані оголошення при цьому лишаються на місці.
 */

export type FilterListingsResult =
  | { ok: true; items: FilterListingRead[]; nextCursor: string | null }
  | { ok: false; code: string; message: string };

/** Скільки оголошень в одній порції. Той самий `DEFAULT_PAGE_SIZE`, що й у бекенду. */
export const LISTINGS_PAGE_SIZE = 20;
