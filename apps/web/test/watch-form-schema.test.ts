/**
 * Схема форми стеження: пресети періоду й правило «хоча б один прапорець».
 *
 * Обидва правила дублюють бекенд навмисно, і обидва ламаються тихо:
 *
 * 1. **Пресети беруться з типу згенерованої схеми**, а не переписані числами.
 *    Розбіжність із бекендом дала б 422 на кожну відправку — з валідною на
 *    вигляд формою.
 * 2. **Зняті всі три прапорці — помилка ще в формі.** Бекенд відповів би 409
 *    `watch_no_notifications`, і ТЗ прямо вимагає показати це **до**
 *    відправки. Помилка при цьому має бути прив'язана до прапорців, а не
 *    висіти безадресним банером.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  CHECK_INTERVAL_PRESETS,
  hasAnyNotification,
  isCheckIntervalPreset,
  watchFormSchema,
  type WatchFormInput,
} from "@/lib/validation/watch";

/** Заповнена форма — щоб у кожному тесті було видно тільки те, що перевіряється. */
function formValues(overrides: Partial<WatchFormInput> = {}): WatchFormInput {
  return {
    url: "https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html",
    check_interval_seconds: "3600",
    notify_price: true,
    notify_content: true,
    notify_removed: true,
    target_price: "",
    ...overrides,
  };
}

/** Повідомлення про помилку конкретного поля — так само, як його читає форма. */
function errorFor(input: WatchFormInput, path: string): string | undefined {
  const parsed = watchFormSchema.safeParse(input);
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === path)?.message;
}

describe("watchFormSchema: період перевірки", () => {
  test("усі чотири пресети приймаються", () => {
    for (const { value } of CHECK_INTERVAL_PRESETS) {
      const parsed = watchFormSchema.safeParse(
        formValues({ check_interval_seconds: String(value) }),
      );

      assert.equal(parsed.success, true, `пресет ${value}`);
      assert.equal(parsed.success && parsed.data.check_interval_seconds, value);
    }
  });

  test("пресети — рівно ті, що в схемі бекенду", () => {
    // Числа тут не «наші»: тип узятий із `WatchCreate`, і цей тест ловить
    // випадок, коли перелік у формі розійшовся з контрактом.
    assert.deepEqual(
      CHECK_INTERVAL_PRESETS.map((preset) => preset.value),
      [900, 3600, 21600, 86400],
    );
  });

  test("значення поза переліком відхиляється ще в формі", () => {
    // 300 секунд — валідний інтервал для *фільтра*, але не для стеження:
    // одна перевірка коштує окремого запиту в OLX.
    assert.equal(isCheckIntervalPreset(300), false);
    assert.match(
      errorFor(formValues({ check_interval_seconds: "300" }), "check_interval_seconds") ?? "",
      /як часто перевіряти/,
    );
  });
});

describe("watchFormSchema: посилання", () => {
  test("порожнє посилання не їде в API", () => {
    assert.match(errorFor(formValues({ url: "   " }), "url") ?? "", /Вставте посилання/);
  });

  test("схема не намагається розібрати посилання сама", () => {
    // Розбір живе на бекенді (`app/olx/links.py`) — він знає про `m.`, голий
    // код і чужі країни. Другий парсер тут був би завжди відсталим, тому
    // навіть очевидно «не те» посилання схема пропускає: причину скаже API.
    const parsed = watchFormSchema.safeParse(
      formValues({ url: "https://www.olx.ua/list/q-iphone/" }),
    );

    assert.equal(parsed.success, true);
  });
});

describe("watchFormSchema: «хоча б одна подія»", () => {
  test("зняті всі три прапорці — помилка ще до відправки", () => {
    const message = errorFor(
      formValues({ notify_price: false, notify_content: false, notify_removed: false }),
      // Прив'язана до першого прапорця групи: так вона показується поруч із
      // тим, що треба виправити, а не безадресним банером угорі.
      "notify_price",
    );

    assert.match(message ?? "", /хоча б один пункт/);
  });

  test("будь-якого одного прапорця досить", () => {
    for (const flag of ["notify_price", "notify_content", "notify_removed"] as const) {
      const parsed = watchFormSchema.safeParse(
        formValues({
          notify_price: false,
          notify_content: false,
          notify_removed: false,
          [flag]: true,
        }),
      );

      assert.equal(parsed.success, true, flag);
    }
  });

  test("hasAnyNotification відповідає правилу схеми", () => {
    // Форма показує підказку саме цією функцією — розійтися зі схемою вона
    // не має права, інакше підказка й помилка суперечили б одна одній.
    assert.equal(hasAnyNotification({}), false);
    assert.equal(hasAnyNotification({ notify_removed: true }), true);
  });
});
