/**
 * Відмова бекенду на стеження → те, що бачить людина.
 *
 * Це головна перевірка задачі, і ламається вона тихо: якщо `switch` за кодом
 * поїде, форма й далі показуватиме **якийсь** текст — просто не той. Тому
 * тести тримають три речі, кожна з яких є вимогою ТЗ:
 *
 * 1. **Коди не зливаються.** «Сторінка пошуку», «чужа країна» і «не OLX» —
 *    три різні поради, а не спільне «невірне посилання».
 * 2. **Тон відповідає причині.** Червоне — лише там, де людина має що
 *    виправити у введеному; 503 і 429 — приглушено, бо вона ні до чого.
 * 3. **`watch_already_exists` не глухий кут** — id наявного стеження
 *    дістається з `details` і стає посиланням.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { formatRetryAfter, watchErrorCopy, type WatchFailureInput } from "@/lib/watches/errors";

/** Відмова «за замовчуванням» — щоб у кожному тесті було видно тільки суть. */
function failure(overrides: Partial<WatchFailureInput> = {}): WatchFailureInput {
  return {
    status: 422,
    code: "validation_error",
    message: "Перевірте заповнені поля",
    fieldErrors: {},
    ...overrides,
  };
}

describe("watchErrorCopy: помилки розбору посилання", () => {
  test("сторінка пошуку — окремий текст із прикладом правильного посилання", () => {
    const copy = watchErrorCopy(failure({ code: "olx_link_not_an_offer" }));

    assert.equal(copy.tone, "field");
    assert.match(copy.message, /сторінку пошуку/);
    // Найчастіша помилка — тому саме тут потрібен приклад, а не сама лише відмова.
    assert.match(copy.hint ?? "", /olx\.ua/);
  });

  test("чужа країна й «не OLX» кажуть різне", () => {
    const foreign = watchErrorCopy(failure({ code: "olx_link_foreign_country" }));
    const notOlx = watchErrorCopy(failure({ code: "olx_link_not_olx" }));

    assert.match(foreign.message, /іншої країни/);
    assert.match(notOlx.message, /не на OLX/);
    // Головне — що вони не злилися в один текст.
    assert.notEqual(foreign.message, notOlx.message);
  });

  test("усі помилки посилання осідають під полем, а не банером", () => {
    for (const code of [
      "olx_link_not_an_offer",
      "olx_link_foreign_country",
      "olx_link_not_olx",
      "olx_link_bad_code",
      "olx_link_empty",
    ]) {
      assert.equal(watchErrorCopy(failure({ code })).tone, "field", code);
    }
  });
});

describe("watchErrorCopy: стан оголошення й стеження", () => {
  test("оголошення вже зняте — банер, а не помилка поля", () => {
    // Посилання правильне, виправляти в полі нічого: стежити нема за чим.
    const copy = watchErrorCopy(failure({ status: 409, code: "watch_listing_gone" }));

    assert.equal(copy.tone, "form");
    assert.match(copy.message, /вже зняте/);
  });

  test("оголошення не знайдено — просить перевірити посилання", () => {
    // 404 від OLX: на відміну від 410, тут найімовірніша причина — саме
    // помилка в посиланні, тому текст веде до поля.
    const copy = watchErrorCopy(failure({ status: 409, code: "watch_listing_not_found" }));

    assert.equal(copy.tone, "field");
    assert.match(copy.message, /не знає/);
  });

  test("дубль дає id наявного стеження, а не глухий кут", () => {
    const copy = watchErrorCopy(
      failure({
        status: 409,
        code: "watch_already_exists",
        fieldErrors: { watch_id: "12" },
      }),
    );

    assert.equal(copy.existingWatchId, 12);
  });

  test("дубль без придатного id не вигадує посилання", () => {
    // `details` можуть не приїхати або приїхати сміттям — краще без
    // посилання, ніж посилання в нікуди.
    const copy = watchErrorCopy(
      failure({ status: 409, code: "watch_already_exists", fieldErrors: { watch_id: "хм" } }),
    );

    assert.equal(copy.existingWatchId, undefined);
  });

  test("ліміт стежень радить, що саме зробити", () => {
    const copy = watchErrorCopy(failure({ status: 409, code: "watch_limit_reached" }));

    assert.equal(copy.tone, "form");
    assert.match(copy.hint ?? "", /Вимкніть|видаліть/);
  });
});

describe("watchErrorCopy: не помилка людини", () => {
  test("503 — приглушено й з порадою спробувати за хвилину", () => {
    // Ключова вимога ТЗ: це не «щось зламалося» — мовчить чужий API.
    const copy = watchErrorCopy(
      failure({ status: 503, code: "watch_olx_unavailable", message: "OLX недоступний" }),
    );

    assert.equal(copy.tone, "notice");
    assert.match(copy.hint ?? "", /за хвилину/);
  });

  test("429 використовує Retry-After, а не абстрактне «пізніше»", () => {
    const copy = watchErrorCopy(
      failure({ status: 429, code: "too_many_requests", retryAfter: 600 }),
    );

    assert.equal(copy.tone, "notice");
    assert.match(copy.hint ?? "", /10 хвилин/);
  });

  test("429 без Retry-After усе одно щось радить", () => {
    const copy = watchErrorCopy(failure({ status: 429, code: "too_many_requests" }));

    assert.equal(copy.tone, "notice");
    assert.match(copy.hint ?? "", /хвилин/);
  });
});

describe("watchErrorCopy: невідомий код", () => {
  test("падає на повідомлення бекенду, а не на власну вигадку", () => {
    // Бекенд пише українською, і показати його текст чесніше, ніж
    // підмінити його загальним «щось пішло не так».
    const copy = watchErrorCopy(
      failure({ status: 409, code: "watch_something_new", message: "Щось конкретне" }),
    );

    assert.equal(copy.message, "Щось конкретне");
    assert.equal(copy.tone, "form");
  });
});

describe("formatRetryAfter", () => {
  test("секунди перетворюються на щось, чим можна скористатися", () => {
    assert.equal(formatRetryAfter(30), "за хвилину");
    assert.equal(formatRetryAfter(600), "через 10 хвилин");
    assert.equal(formatRetryAfter(3600), "через 1 годину");
    assert.equal(formatRetryAfter(7200), "через 2 години");
  });

  test("сміття не перетворюється на «через NaN хвилин»", () => {
    assert.equal(formatRetryAfter(0), "за хвилину");
    assert.equal(formatRetryAfter(Number.NaN), "за хвилину");
    assert.equal(formatRetryAfter(-5), "за хвилину");
  });
});
