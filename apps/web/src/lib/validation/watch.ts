import { z } from "zod";

import type { WatchCreate } from "@/lib/api/types";
import { optionalDecimal } from "@/lib/validation/decimal";

/**
 * Валідація форми стеження.
 *
 * Як і у фільтрів (`lib/validation/filter.ts`), це **зручність, а не захист**:
 * бекенд перевіряє все повторно. Але два правила тут коштують окремої уваги,
 * бо без них людина впиралася б у помилку вже після запиту:
 *
 * 1. **Порожнє посилання** — бекенд відповів би 422 `olx_link_empty`, і це був
 *    би похід у мережу заради того, що видно на місці.
 * 2. **Знято всі три прапорці** — бекенд відповідає 409 `watch_no_notifications`,
 *    а ТЗ вимагає показати це **в формі до відправки**, а не червоною
 *    помилкою після. Правило живе тут, щоб форма й дія перевіряли його одним
 *    і тим самим кодом.
 *
 * Цільова ціна ("нижче 20 000") валідується тут як звичайне десяткове поле;
 * валюти в формі немає навмисно — її ставить бекенд із самого оголошення, бо
 * взяти її у формі більше нізвідки (`WatchService._target_currency`).
 *
 * Саме посилання тут **не розбирається**: розбір живе на бекенді
 * (`app/olx/links.py`), він знає про `m.`/`www.`/голий код і про чужі країни,
 * і другий, завжди відсталий парсер на фронтенді був би гіршим за похід у API.
 * Тому перевіряємо лише «щось непорожнє», а причину відмови показуємо за
 * `code` (`lib/watches/errors.ts`).
 */

/**
 * Пресети періоду перевірки.
 *
 * ⚠️ Числа **не дублюються руками**: тип узятий зі згенерованої схеми
 * (`WatchCreate["check_interval_seconds"]`), тож зміна пресетів на бекенді
 * зламає збірку тут, а не мовчки розійдеться з API.
 */
export type CheckIntervalPreset = WatchCreate["check_interval_seconds"];

/** Стеля цільової ціни — те, що вміщає `numeric(14,2)` на бекенді. */
export const MAX_TARGET_PRICE = 999_999_999_999.99;

export const CHECK_INTERVAL_PRESETS: readonly { value: CheckIntervalPreset; label: string }[] = [
  { value: 900, label: "кожні 15 хвилин" },
  { value: 3600, label: "щогодини" },
  { value: 21600, label: "кожні 6 годин" },
  { value: 86400, label: "раз на добу" },
];

/** Період за замовчуванням — той самий, що й у схеми бекенду. */
export const DEFAULT_CHECK_INTERVAL: CheckIntervalPreset = 3600;

const PRESET_VALUES = CHECK_INTERVAL_PRESETS.map((preset) => preset.value);

/** Чи це один із дозволених пресетів — і водночас звуження типу до нього. */
export function isCheckIntervalPreset(value: number): value is CheckIntervalPreset {
  return (PRESET_VALUES as readonly number[]).includes(value);
}

export const watchFormSchema = z
  .object({
    // Рядком, бо саме так значення приходить із `<input>`; на виході — те, що
    // їде в API. Тримаємо як є, без нормалізації: бекенд приймає і `m.olx.ua`,
    // і голий код, і хвіст `?utm_source=…`.
    url: z.string().trim().min(1, "Вставте посилання на оголошення"),
    // Рядком із `<select>` — на виході число одного з пресетів.
    check_interval_seconds: z
      .string()
      .refine(
        (value) => isCheckIntervalPreset(Number(value)),
        "Оберіть, як часто перевіряти оголошення",
      )
      .transform((value) => Number(value) as CheckIntervalPreset),
    notify_price: z.boolean(),
    notify_content: z.boolean(),
    notify_removed: z.boolean(),
    // Порожнє поле = `null` = «порога немає», тобто сповіщати про будь-яку
    // зміну ціни. Рядком до самого API — див. `lib/validation/decimal.ts`.
    target_price: optionalDecimal({
      label: "Цільова ціна",
      max: MAX_TARGET_PRICE,
      tooBig: "завелике значення",
    }),
  })
  // Те саме правило, що на бекенді (409 `watch_no_notifications`). Помилка
  // навмисно прив'язана до `notify_price` — до першого прапорця групи: так
  // вона показується поруч із тим, що треба виправити, а не банером угорі.
  .refine((values) => values.notify_price || values.notify_content || values.notify_removed, {
    message: "Оберіть хоча б одну подію — інакше стеження мовчатиме про все",
    path: ["notify_price"],
  });

export type WatchFormInput = z.input<typeof watchFormSchema>;
export type WatchFormValues = z.output<typeof watchFormSchema>;

/**
 * Чи налаштований поріг, який усе одно нічого не зробить.
 *
 * Цільова ціна **глушить** події про ціну, а не вмикає їх (див.
 * `apps/api/app/models/listing_watch.py`). Тому «поріг є, а `notify_price`
 * знято» — це мовчання, і сказати про це треба в формі: помилкою тут воно не є
 * (стеження цілком валідне), але людина, яка щойно вписала «нижче 20 000»,
 * очікує протилежного.
 */
export function hasIdleTargetPrice(values: {
  notify_price?: boolean;
  target_price?: string;
}): boolean {
  return Boolean(values.target_price?.trim()) && !values.notify_price;
}

/** Чи вибрано хоч одну подію — для стану кнопки ще до спроби відправити. */
export function hasAnyNotification(values: {
  notify_price?: boolean;
  notify_content?: boolean;
  notify_removed?: boolean;
}): boolean {
  return Boolean(values.notify_price || values.notify_content || values.notify_removed);
}
