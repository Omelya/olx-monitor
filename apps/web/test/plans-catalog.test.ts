/**
 * Сітка полиць: що читач робить із відповіддю `GET /plans` і чого не робить.
 *
 * Перевіряються рішення, кожне з яких коштувало б неправди на екрані:
 *
 * 1. **Порядок полиць — контракт API, а не наша думка.** Бекенд віддає їх від
 *    меншої до більшої (`free`, потім `paid`), і клієнт малює в цьому порядку.
 *    Пересортувати «як зручніше» означало б завести другу думку про те, яка
 *    полиця більша, — і вона розійшлася б із бекендом мовчки, щойно там
 *    з'явиться третя.
 * 2. **Нічого не відфільтровано.** Полиця, яку клієнт не знає в обличчя, має
 *    доїхати до верстки, а не зникнути з прайса.
 * 3. **Невдала відповідь не валить сторінку.** `/plans` — публічний прайс, і
 *    недоступний бекенд має дати врізку з причиною, а не порожній екран і не
 *    виняток на рендері.
 * 4. **Чисел сітки в коді вебу немає.** Це не стиль, а борг §7.9 п. 31:
 *    хардкод `MIN_CHECK_INTERVAL_SECONDS = 180` уже одного разу показував
 *    free-користувачу межу **чужої** полиці, після чого бекенд відповідав 422.
 * 5. **Кнопки, що ведуть у нікуди, немає.** Білінгу в сервісі нема, полицю
 *    міняє адміністратор — тож текст описує реальний спосіб, а не обіцяє
 *    перехід, якого продукт не тримає. Ціни теж немає: її навмисно немає і в
 *    самій відповіді API (задача 803).
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, test } from "node:test";
import { fileURLToPath } from "node:url";

import type { PlanRead } from "@/lib/api/types";
import {
  CURRENT_PLAN_MARK,
  isCurrentPlan,
  planAxes,
  planLabel,
  PLAN_AXES,
  PLAN_CHANGE_NOTE,
  PLAN_LABELS,
  toPlansResult,
  webhookLabel,
} from "@/lib/plans/contract";

const FREE: PlanRead = {
  name: "free",
  max_active_filters: 3,
  max_active_watches: 3,
  min_check_interval_seconds: 21_600,
  webhook_allowed: false,
};

const PAID: PlanRead = {
  name: "paid",
  max_active_filters: 10,
  max_active_watches: 20,
  min_check_interval_seconds: 180,
  webhook_allowed: true,
};

describe("toPlansResult", () => {
  test("віддає обидві полиці в порядку API — не пересортовує", () => {
    const result = toPlansResult({ ok: true, data: { plans: [FREE, PAID] } });
    assert.equal(result.ok, true);
    assert.ok(result.ok);
    assert.deepEqual(
      result.plans.map((plan) => plan.name),
      ["free", "paid"],
    );
  });

  test("порядок відповіді зберігається, навіть якщо він «неправильний»", () => {
    // Якщо бекенд колись віддасть інший порядок, це його рішення, а не наше:
    // саме він знає, яка полиця більша. Тихе сортування на клієнті сховало б
    // зміну контракту замість того, щоб її показати.
    const result = toPlansResult({ ok: true, data: { plans: [PAID, FREE] } });
    assert.ok(result.ok);
    assert.deepEqual(
      result.plans.map((plan) => plan.name),
      ["paid", "free"],
    );
  });

  test("не фільтрує незнайомих полиць", () => {
    // Третя полиця в бекенді з'явиться раніше, ніж підпис до неї у вебі.
    // Викинути її означало б показати людині неповний прайс.
    const extra = { ...PAID, name: "enterprise" } as unknown as PlanRead;
    const result = toPlansResult({ ok: true, data: { plans: [FREE, PAID, extra] } });
    assert.ok(result.ok);
    assert.equal(result.plans.length, 3);
  });

  test("невдала відповідь віддає причину, а не кидає виняток", () => {
    const failure = {
      status: 503,
      code: "service_unavailable",
      message: "Сервіс тимчасово недоступний",
      fieldErrors: {},
    };
    const result = toPlansResult({ ok: false, failure });
    assert.equal(result.ok, false);
    assert.ok(!result.ok);
    // Врізка `ApiErrorState` показує саме це повідомлення — сторінка живе далі.
    assert.equal(result.failure.message, "Сервіс тимчасово недоступний");
  });
});

describe("підписи полиць", () => {
  test("обидві відомі полиці мають людську назву", () => {
    assert.equal(planLabel("free"), "Безкоштовний");
    assert.equal(planLabel("paid"), "Платний");
  });

  test("невідома полиця показується як є, а не зникає", () => {
    assert.equal(planLabel("enterprise"), "enterprise");
  });

  test("перелік підписів повний — це `Record`, а не `satisfies`", () => {
    // `Record<PlanName, string>` ламає збірку, коли в об'єднанні з'явиться
    // новий член; `satisfies` не зламає ніколи (так із дозволених статусів
    // історії колись тихо випав `archived`). Тест сторожить сам перелік.
    assert.deepEqual(Object.keys(PLAN_LABELS).sort(), ["free", "paid"]);
  });
});

describe("осі полиці", () => {
  test("усі чотири осі беруться з відповіді, у сталому порядку", () => {
    assert.deepEqual(
      planAxes(FREE).map((axis) => axis.key),
      ["maxActiveFilters", "maxActiveWatches", "minCheckInterval", "webhook"],
    );
  });

  test("числа доїжджають з полів API, а не з назви полиці", () => {
    const paid = planAxes(PAID);
    assert.equal(paid[0]?.text, "10");
    assert.equal(paid[1]?.text, "20");
    // Інтервал лишається секундами: у слова його перекладає `formatCheckInterval`,
    // єдиний форматувальник для показу — другого заводити не можна.
    assert.equal(paid[2]?.seconds, 180);
    assert.equal(paid[3]?.text, "Є");
    assert.equal(planAxes(FREE)[3]?.text, "Немає");
  });

  test("вебхук читається словами про наявність, а не про заборону", () => {
    for (const text of [webhookLabel(true), webhookLabel(false)]) {
      assert.ok(!text.toLowerCase().includes("заборон"), text);
    }
  });

  test("підписи осей однакові в налаштуваннях і в сітці", () => {
    // Один перелік на два місця: інакше «Активних фільтрів» у власній картці й
    // у чужому стовпці почали б називатися по-різному, і зіставити стало б ніяк.
    for (const axis of planAxes(FREE)) {
      assert.equal(axis.label, PLAN_AXES[axis.key]);
    }
  });
});

describe("позначка «ваша полиця»", () => {
  test("позначається рівно своя", () => {
    assert.equal(isCurrentPlan("paid", "paid"), true);
    assert.equal(isCurrentPlan("free", "paid"), false);
  });

  test("непрочитаний профіль не позначає жодної — чужої полиці не показуємо", () => {
    // Написати людині з платною полицею «ви тут» під безкоштовною — збрехати
    // їй про стан її ж акаунта. Порожньої позначки такої шкоди не робить.
    assert.equal(isCurrentPlan("free", undefined), false);
    assert.equal(isCurrentPlan("paid", undefined), false);
  });

  test("позначка названа словами, а не «поточний тариф №»", () => {
    assert.match(CURRENT_PLAN_MARK, /тариф/i);
  });
});

describe("текст про зміну полиці", () => {
  test("названо реальний спосіб — адміністратора", () => {
    assert.match(PLAN_CHANGE_NOTE, /адміністратор/i);
  });

  test("нічого не обіцяє й нікуди не веде", () => {
    // Кнопка «Перейти на платну» / «Оплатити» — обіцянка, якої продукт не
    // тримає: білінгу немає (рішення власника від 05.09.2026).
    for (const word of ["оплат", "перейти на платну", "купити", "незабаром", "скоро"]) {
      assert.ok(
        !PLAN_CHANGE_NOTE.toLowerCase().includes(word),
        `«${word}» у тексті: ${PLAN_CHANGE_NOTE}`,
      );
    }
  });

  test("ціни немає — її немає і в самій відповіді API", () => {
    assert.ok(!/\d/.test(PLAN_CHANGE_NOTE), PLAN_CHANGE_NOTE);
    assert.ok(!PLAN_CHANGE_NOTE.includes("₴"), PLAN_CHANGE_NOTE);
  });
});

describe("чисел сітки в коді вебу немає", () => {
  // 🔴 Борг §7.9 п. 31 дослівно: веб тримав `MIN_CHECK_INTERVAL_SECONDS = 180`,
  // число **чужої** полиці, і free-користувач проходив клієнтську валідацію,
  // а потім ловив 422. Один хардкод у дереві лишився навмисно — він так і
  // названий, `FALLBACK_MIN_CHECK_INTERVAL_SECONDS`, і живе не тут.
  const HERE = dirname(fileURLToPath(import.meta.url));
  const SOURCES = [
    "src/lib/plans/contract.ts",
    "src/lib/plans/data.ts",
    "src/components/plans/plan-grid.tsx",
    "src/components/account/plan-summary.tsx",
    "src/app/plans/page.tsx",
  ];

  for (const relative of SOURCES) {
    test(`${relative} не містить чисел полиць`, () => {
      const source = readFileSync(resolve(HERE, "..", relative), "utf8");
      // Коментарі й докстрінги пояснюють борг і числа в ньому називають — це
      // якраз добре; шукаємо їх у коді, тобто після зняття коментарів.
      const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
      for (const number of ["21600", "21_600", "180", "3600", "3_600", "199"]) {
        assert.ok(!code.includes(number), `${relative}: число сітки «${number}» у коді`);
      }
    });
  }
});
