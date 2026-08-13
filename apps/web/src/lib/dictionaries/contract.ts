import type { DictionarySource } from "@/lib/api/types";

/**
 * Контракт між Route Handler-ами `/api/dictionaries/*` і браузером.
 *
 * Окремий файл, бо його імпортують обидві сторони: серверні хендлери і
 * клієнтський хук. Тримати його в одному з них означало б тягнути `server-only`
 * у бандл або серверний код у клієнтський модуль.
 *
 * Формат навмисно не кидає винятків: недоступний довідник — це очікуваний стан
 * (OLX за WAF, кеш порожній), і форма на нього реагує перемиканням на ручне
 * введення id, а не аварійним екраном.
 */

export type DictionaryResult<T> =
  { ok: true; items: T[]; source: DictionarySource } | { ok: false; code: string; message: string };
