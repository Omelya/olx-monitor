/**
 * Що журнал показує з `details` — і чого не показує ніколи.
 *
 * 🔴 **Журнал не показує секретів.** Бекенд їх туди й не кладе, але сирий дамп
 * невідомого об'єкта — це саме той спосіб, у який колись показали б і те, чого
 * не збиралися: досить одного нового поля в `details`. Тому виводяться лише
 * скаляри, а вкладений об'єкт позначається трикрапкою.
 *
 * 🔴 **«Було → стало» читається як речення.** Ключі об'єкта в JS ідуть у
 * порядку вставки, а не в осмисленому, тож без явного впорядкування журнал
 * показував би «стало Платний, було Безкоштовний» — тобто зміну навпаки.
 *
 * ⚠️ Значення проходять через ті самі словники, що й решта екранів
 * (`ROLE_LABEL`, `PLAN_LABEL`): «free» в журналі й «Безкоштовний» в картці
 * читалися б як два різні поняття.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { ACTION_LABEL, SIGNAL_LABEL, detailEntries, detailValueLabel } from "@/lib/admin/labels";

describe("Розбір details журналу", () => {
  test("зміна полиці читається як «було → стало» людською мовою", () => {
    const entries = detailEntries({ from: "free", to: "paid" });

    assert.deepEqual(entries, [
      { label: "Було", value: "Безкоштовний" },
      { label: "Стало", value: "Платний" },
    ]);
  });

  test("порядок «було → стало» не залежить від порядку ключів у відповіді", () => {
    // JS зберігає порядок вставки, тож без явного впорядкування цей запис
    // прочитався б як зміна в протилежний бік.
    const entries = detailEntries({ to: "moderator", from: "user" });

    assert.deepEqual(
      entries.map((entry) => entry.label),
      ["Було", "Стало"],
    );
    assert.deepEqual(
      entries.map((entry) => entry.value),
      ["Користувач", "Модератор"],
    );
  });

  test("порожній і відсутній details не ламають рядок журналу", () => {
    // Дії, які нічого не міняють (перегляд вмісту), приходять без подробиць —
    // і рядок має лишитися на місці, а не зникнути.
    assert.deepEqual(detailEntries(null), []);
    assert.deepEqual(detailEntries(undefined), []);
    assert.deepEqual(detailEntries({}), []);
  });

  test("блокування читається словами, а не голим `false`", () => {
    // 🔴 Саме такий `details` пише бекенд для `user_blocked`
    // (`{"is_active": false}`), і без власного підпису рядок журналу
    // виглядав би як «Заблоковано акаунт … false» — тобто дамп поля замість
    // запису про те, що сталося.
    assert.deepEqual(detailEntries({ is_active: false }), [
      { label: "Доступ", value: "відібрано" },
    ]);
    assert.deepEqual(detailEntries({ is_active: true }), [{ label: "Доступ", value: "повернуто" }]);
  });

  test("булеве без власного підпису лишається читабельним", () => {
    // Запасна гілка: новий булевий ключ у `details` має дати «так/ні», а не
    // сире `false`, яке на екрані ні про що не каже.
    assert.deepEqual(detailEntries({ webhook_allowed: true }), [
      { label: "webhook_allowed", value: "так" },
    ]);
  });

  test("невідомий ключ показується як є, а не ховається", () => {
    // Нове поле в `details` краще побачити сирим ключем, ніж не побачити:
    // журнал, який мовчки викидає невідоме, перестає бути журналом.
    assert.deepEqual(detailEntries({ window_hours: 24 }), [{ label: "window_hours", value: "24" }]);
  });

  test("вкладений об'єкт не виливається в екран дампом", () => {
    // Контрактом такого не передбачено, але саме так і показують те, чого не
    // збиралися: тому — трикрапка, а не `[object Object]` і не JSON.
    const entries = detailEntries({ config: { token: "s3cret" } });

    assert.deepEqual(entries, [{ label: "config", value: "…" }]);
    // Окремо від `deepEqual` навмисно: перевіряємо не форму, а те, що самого
    // секрету в тексті немає — саме це твердження і має пережити зміну форми.
    assert.doesNotMatch(JSON.stringify(entries), /s3cret/);
  });

  test("невідомий рядок лишається собою — перекладати його нема з чого", () => {
    assert.equal(detailValueLabel("something_new"), "something_new");
    assert.equal(detailValueLabel(null), "—");
    assert.equal(detailValueLabel(true), "так");
  });
});

describe("Підписи дій журналу", () => {
  test("кожна дія зі словника бекенда має український підпис", () => {
    // `Record<AdminAction, string>` уже ламає `tsc` на новій дії — цей тест
    // ловить інше: підпис, залишений порожнім або сирим кодом.
    for (const [code, label] of Object.entries(ACTION_LABEL)) {
      assert.ok(label.length > 0, `дія ${code} без підпису`);
      assert.notEqual(label, code, `дія ${code} показується сирим кодом`);
    }
  });
});

describe("Підписи сигналів антифроду", () => {
  /** Коди з `app/services/antifraud.py` — усі чотири, які сервіс уміє видавати. */
  const BACKEND_SIGNALS = ["shared_ip", "email_alias", "registration_burst", "abuse_burst"];

  test("кожен сигнал бекенда має український підпис", () => {
    // 🔴 `Record<Union, …>` тут неможливий — `code` приходить звичайним
    // рядком, — тож повноту доводиться тримати тестом. Без нього новий сигнал
    // показувався б у переліку сирим кодом, і рядок читався б як дамп.
    for (const code of BACKEND_SIGNALS) {
      assert.ok(SIGNAL_LABEL[code], `сигнал ${code} без підпису`);
      assert.notEqual(SIGNAL_LABEL[code], code, `сигнал ${code} показується сирим кодом`);
    }
  });

  test("підпис не переказує пояснення, а лише називає сигнал", () => {
    // Уся суть — цифри, пороги й застереження — має лишатися в `detail` з
    // бекенда: там вона написана разом із порогами. Коротка назва, яка почне
    // переказувати її своїми словами, розійдеться з конфігом мовчки.
    for (const label of Object.values(SIGNAL_LABEL)) {
      assert.ok(label.length <= 24, `підпис «${label}» задовгий — це вже переказ`);
      assert.doesNotMatch(label, /\d/, `у підписі «${label}» цифри — вони належать поясненню`);
    }
  });
});
