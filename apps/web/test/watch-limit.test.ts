/**
 * Ліміт полиці стежень → діалог, який бачить людина, коли тисне «обране».
 *
 * Ламається це тихо й у найгіршому місці: ліміт упирається саме в тих, хто
 * сервісом користується найактивніше, і побачити помилку тут означає побачити
 * її на живих людях. Тому тести тримають рівно те, що є вимогою задачі:
 *
 * 1. **Число з бекенду, а не з коду фронтенду.** Ліміт приходить у `details`,
 *    і саме він потрапляє в текст; вшите «5» розійшлося б із тарифом мовчки
 *    на першій же зміні планів.
 * 2. **Пропозиція ширшої полиці — тільки коли вона існує.** На `free` є куди
 *    рости, на платній полиці — ні, і обіцяти там більше було б брехнею.
 * 3. **Порада звільнити місце є завжди** — це єдина дія, доступна людині
 *    негайно, без адміністратора й без тарифів.
 * 4. **Деградація без `details`.** Якщо бекенд не передав ліміт чи план,
 *    діалог лишається осмисленим і показує повідомлення сервера.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { WatchFailureInput } from "@/lib/watches/errors";
import { WATCH_LIMIT_CODE, isWatchLimitFailure, watchLimitCopy } from "@/lib/watches/limit";

/** Відмова «ліміт вичерпано» так, як її віддає бекенд. */
function failure(overrides: Partial<WatchFailureInput> = {}): WatchFailureInput {
  return {
    status: 409,
    code: WATCH_LIMIT_CODE,
    message: "Досягнуто ліміт активних стежень (5).",
    fieldErrors: { limit: "5", plan: "free" },
    ...overrides,
  };
}

describe("isWatchLimitFailure: ліміт відрізняється від решти відмов", () => {
  test("свій код упізнається", () => {
    assert.equal(isWatchLimitFailure(failure()), true);
  });

  test("чужі коди — ні: інакше діалог про тариф вискакував би на будь-якій помилці", () => {
    assert.equal(isWatchLimitFailure(failure({ code: "watch_already_exists" })), false);
    assert.equal(isWatchLimitFailure(failure({ code: "unauthorized" })), false);
  });
});

describe("watchLimitCopy: число береться з відповіді бекенду", () => {
  test("ліміт із details потрапляє в текст", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "5", plan: "free" } }));

    assert.match(copy.message, /5/);
    assert.equal(copy.limit, 5);
    assert.equal(copy.plan, "free");
  });

  test("інший тариф — інше число, без жодного вшитого значення", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "50", plan: "pro" } }));

    assert.match(copy.message, /50/);
    assert.equal(copy.limit, 50);
  });

  test("однина й множина узгоджені — «1 стеження», а не «1 стежень»", () => {
    const one = watchLimitCopy(failure({ fieldErrors: { limit: "1", plan: "free" } }));
    const five = watchLimitCopy(failure({ fieldErrors: { limit: "5", plan: "free" } }));

    assert.match(one.message, /1 стеження/);
    assert.match(five.message, /5 стежень/);
  });
});

describe("watchLimitCopy: пропозиція тарифу з'являється лише там, де є куди рости", () => {
  test("free — показуємо тарифи", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "5", plan: "free" } }));

    assert.equal(copy.showPlans, true);
    assert.ok(copy.upgrade);
  });

  test("платний тариф — жодної обіцянки ширшої полиці", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "50", plan: "pro" } }));

    assert.equal(copy.showPlans, false);
    assert.equal(copy.upgrade, undefined);
  });

  test("порада звільнити місце є в обох випадках — це єдина негайна дія", () => {
    for (const plan of ["free", "pro"]) {
      const copy = watchLimitCopy(failure({ fieldErrors: { limit: "5", plan } }));
      assert.match(copy.hint, /вимкн|видал/i);
    }
  });
});

describe("watchLimitCopy: деградація, коли details неповні", () => {
  test("без ліміту — показуємо повідомлення сервера, а не «undefined стежень»", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: {} }));

    assert.equal(copy.limit, undefined);
    assert.equal(copy.message, "Досягнуто ліміт активних стежень (5).");
    assert.doesNotMatch(copy.message, /undefined|NaN/);
  });

  test("нечислове значення ліміту не просочується в текст", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "багато", plan: "free" } }));

    assert.equal(copy.limit, undefined);
    assert.doesNotMatch(copy.message, /NaN/);
  });

  test("без плану пропозиції тарифу немає: мовчання — не привід кликати на тарифи", () => {
    const copy = watchLimitCopy(failure({ fieldErrors: { limit: "5" } }));

    assert.equal(copy.showPlans, false);
  });

  test("заголовок є завжди — діалог без назви виглядав би зламаним", () => {
    assert.ok(watchLimitCopy(failure({ fieldErrors: {} })).title);
  });
});
