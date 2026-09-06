/**
 * Інтервал перевірки на різних полицях — борг №31 §7.9.
 *
 * Симптом, який тут закривається: форма хардкодила `MIN_CHECK_INTERVAL_SECONDS
 * = 180` — число **платної** полиці. Free-користувач бачив у випадайці «кожні
 * 3 хвилини», обирав їх, проходив клієнтську валідацію й ловив `422` вже після
 * «Зберегти».
 *
 * 🔴 Тому тут перевіряються **обидві полиці**, і кожна — двома різними
 * способами, бо в живій помилці їх було саме два:
 *
 * 1. **Схема** (`makeFilterFormSchema`) — чи відхиляється те, що відхилить
 *    бекенд;
 * 2. **Перелік пресетів** (`checkIntervalOptions`) — чи можна таке взагалі
 *    обрати. Полагодити лише схему було б недостатньо: людина, яка бачить у
 *    випадайці «кожні 3 хвилини», обере їх і отримає ту саму помилку, просто
 *    на клієнті замість сервера. Критерій місії — «не може обрати в
 *    інтерфейсі інтервал, який бекенд відхилить», а не «побачить помилку
 *    раніше».
 *
 * Числа полиць — не наші: їх рахує `PlanLimits.resolve()`
 * (`apps/api/app/services/plans.py`) і віддає `GET /me` полем
 * `min_check_interval_seconds`. Тут вони стоять як **вхідні дані тесту**,
 * тобто рівно так, як приходять із бекенду, — а не як константи фронтенду.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  checkIntervalOptions,
  FALLBACK_MIN_CHECK_INTERVAL_SECONDS,
  formatInterval,
  makeFilterFormSchema,
  MAX_CHECK_INTERVAL_SECONDS,
  type FilterFormInput,
} from "@/lib/validation/filter";

/** Числа, які віддає `GET /me` на кожній полиці (`PlanLimits.resolve()`). */
const FREE_MIN = 21600;
const PAID_MIN = 180;

/** Мінімально осмислена форма — щоб у тесті було видно тільки інтервал. */
function formValues(checkInterval: string): FilterFormInput {
  return {
    name: "Фільтр",
    query: "ноутбук",
    exclude_words: "",
    category_id: "",
    region_id: "",
    city_id: "",
    district_id: "",
    distance: "",
    price_from: "",
    price_to: "",
    price_drop_min_percent: "",
    price_drop_min_amount: "",
    listing_max_age_days: "",
    currency: "",
    state: [],
    owner_type: "",
    check_interval_seconds: checkInterval,
    is_active: true,
    extras: {},
  };
}

/** Повідомлення про помилку по полю інтервалу, або `undefined`, якщо його прийняли. */
function intervalError(minCheckIntervalSeconds: number, checkInterval: string) {
  const parsed = makeFilterFormSchema(minCheckIntervalSeconds).safeParse(formValues(checkInterval));
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path[0] === "check_interval_seconds")?.message;
}

/** Самі числа пресетів — підписи тут не важать. */
function optionValues(minCheckIntervalSeconds: number) {
  return checkIntervalOptions(minCheckIntervalSeconds).map(({ value }) => value);
}

describe("інтервал перевірки: полиця free", () => {
  test("3 хвилини — те, на чому ловився 422, — відхиляє вже форма", () => {
    assert.notEqual(intervalError(FREE_MIN, "180"), undefined);
  });

  test("5 хвилин із живого сценарію («обрав — і 422») теж відхиляє форма", () => {
    assert.notEqual(intervalError(FREE_MIN, "300"), undefined);
  });

  test("година більше не проходить: мінімум полиці переїхав на 6 годин", () => {
    assert.notEqual(intervalError(FREE_MIN, "3600"), undefined);
  });

  test("6 годин — мінімум полиці — приймається", () => {
    assert.equal(intervalError(FREE_MIN, String(FREE_MIN)), undefined);
  });

  test("рідше за мінімум — теж приймається", () => {
    assert.equal(intervalError(FREE_MIN, "86400"), undefined);
  });

  test("🔴 у випадайці немає жодного варіанта, який бекенд відхилить", () => {
    const values = optionValues(FREE_MIN);
    assert.ok(values.length > 0, "перелік не може бути порожнім");
    for (const value of values) {
      assert.ok(value >= FREE_MIN, `пресет ${value} с бекенд відхилить на free`);
      assert.equal(
        intervalError(FREE_MIN, String(value)),
        undefined,
        `пресет ${value} с показуємо, але схема його ж і відхиляє`,
      );
    }
  });

  test("ні хвилинних, ні погодинних пресетів у випадайці немає", () => {
    assert.deepEqual(optionValues(FREE_MIN), [21600, 43200, 86400]);
  });

  test("поріг полиці сам є пресетом — інакше вона повільніша, ніж їй дозволено", () => {
    assert.ok(
      optionValues(FREE_MIN).includes(FREE_MIN),
      "6 год мають бути у випадайці: це і є найшвидше, що дозволено на free",
    );
  });

  test("текст помилки називає межу словами, а не «21600 секунд»", () => {
    assert.match(String(intervalError(FREE_MIN, "300")), /раз на 6 год/);
  });
});

describe("інтервал перевірки: полиця paid", () => {
  test("3 хвилини платна полиця приймає — і далі бачить їх у випадайці", () => {
    assert.equal(intervalError(PAID_MIN, "180"), undefined);
    assert.ok(optionValues(PAID_MIN).includes(180));
  });

  test("платній полиці видно всі пресети", () => {
    assert.deepEqual(
      optionValues(PAID_MIN),
      [180, 300, 600, 1800, 3600, 10800, 21600, 43200, 86400],
    );
  });

  test("частіше за 3 хвилини не можна й тут — стеля платної полиці лишається", () => {
    assert.notEqual(intervalError(PAID_MIN, "60"), undefined);
  });

  test("рідше за добу не можна на жодній полиці", () => {
    assert.notEqual(intervalError(PAID_MIN, String(MAX_CHECK_INTERVAL_SECONDS + 1)), undefined);
  });
});

describe("інтервал перевірки: полиці не плутаються між собою", () => {
  /**
   * Суть фіксу одним твердженням: одне й те саме значення дає різний результат
   * на різних полицях. Якщо колись хтось знову вставить сюди константу — байдуже
   * яку, 180 чи 3600, — цей тест впаде, бо константа дасть однакову відповідь
   * обом.
   */
  test("180 с: free відхиляє, paid приймає", () => {
    assert.notEqual(intervalError(FREE_MIN, "180"), undefined);
    assert.equal(intervalError(PAID_MIN, "180"), undefined);
  });

  test("випадайка free — підмножина випадайки paid, і коротша за неї", () => {
    const free = optionValues(FREE_MIN);
    const paid = optionValues(PAID_MIN);
    assert.ok(free.length < paid.length);
    assert.ok(free.every((value) => paid.includes(value)));
  });
});

describe("запасне число, коли /me не відповів", () => {
  /**
   * Fallback навмисно **ширший** за обидві полиці: форма не забороняє того, що
   * бекенд дозволяє. Помилитися в цей бік дешевше — зайве відсіє бекенд
   * зрозумілим `422`, тоді як зворотний вибір (число free) тихо сховав би від
   * платної полиці більшість її пресетів без жодного пояснення.
   */
  test("не вужчий за жодну з полиць", () => {
    assert.ok(FALLBACK_MIN_CHECK_INTERVAL_SECONDS <= FREE_MIN);
    assert.ok(FALLBACK_MIN_CHECK_INTERVAL_SECONDS <= PAID_MIN);
  });

  test("із ним видно повний перелік пресетів", () => {
    assert.deepEqual(optionValues(FALLBACK_MIN_CHECK_INTERVAL_SECONDS), optionValues(PAID_MIN));
  });
});

describe("formatInterval", () => {
  test("межі обох полиць читаються словами", () => {
    assert.equal(formatInterval(PAID_MIN), "раз на 3 хв");
    assert.equal(formatInterval(FREE_MIN), "раз на 6 год");
    assert.equal(formatInterval(MAX_CHECK_INTERVAL_SECONDS), "раз на добу");
  });

  test("проміжні значення не виглядають як помилка", () => {
    assert.equal(formatInterval(10800), "раз на 3 год");
    assert.equal(formatInterval(300), "раз на 5 хв");
    assert.equal(formatInterval(90), "раз на 90 с");
  });
});
