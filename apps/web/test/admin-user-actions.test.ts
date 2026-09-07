/**
 * Що видно в картці чужого акаунта — і кому.
 *
 * 🔴 Перевіряється не «функція повертає об'єкт», а **розкладка прав по ролях**,
 * і вона несиметрично дорога в обидва боки. Показати модератору видачу ролей —
 * це обіцянка, яку бекенд відхилить (`403 superadmin_required`): людина
 * заповнить причину, натисне кнопку й отримає відмову замість роботи. Сховати
 * дію від суперадміна — відправити його робити те саме скриптом на сервері.
 *
 * 🔴 Окремо зафіксовано, що **блокування доступне обом ролям**: це і є робота
 * модератора, і найтихіший спосіб її зламати — сховати блокування «про всяк
 * випадок» разом із ролями, бо обидві дії адмінські.
 *
 * ⚠️ Причина, з якої тут перевіряється чиста функція, а не компонент: умова
 * всередині JSX не перевіряється нічим, а `node --test` до React не ходить
 * (див. `test/resolve-alias.mjs`).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { availableActions } from "@/lib/admin/users-contract";
import { isSuperadmin } from "@/lib/auth/roles";
import type { UserRole } from "@/lib/api/types";

/** Ролі, які взагалі потрапляють в адмінку. Звичайного користувача сюди не пускає layout. */
const ADMIN_ROLES: UserRole[] = ["moderator", "superadmin"];

describe("Видимість дій над акаунтом", () => {
  test("модератор не бачить ні полиці, ні ролі", () => {
    const actions = availableActions(isSuperadmin("moderator"));

    // Головне твердження файлу. `false` тут означає саме «не малювати», а не
    // «намалювати сірим»: сіра кнопка обіцяє дію, якої в цієї людини немає.
    assert.equal(actions.plan, false);
    assert.equal(actions.role, false);
  });

  test("модератор бачить блокування — це і є його робота", () => {
    assert.equal(availableActions(isSuperadmin("moderator")).block, true);
  });

  test("суперадмін бачить усі три дії", () => {
    const actions = availableActions(isSuperadmin("superadmin"));

    assert.deepEqual(actions, { block: true, plan: true, role: true });
  });

  test("блокування доступне кожній ролі адміністрації", () => {
    // Перебір, а не два рядки поспіль: нова роль у схемі має або з'явитися
    // тут свідомо, або лишити тест на місці як нагадування.
    for (const role of ADMIN_ROLES) {
      assert.equal(availableActions(isSuperadmin(role)).block, true, `роль ${role}`);
    }
  });

  test("прапорець, а не роль: розкладка ролей лишається в одному місці", () => {
    // Функція нічого не знає про назви ролей навмисно — інакше в застосунку
    // з'явився б другий словник прав, який мовчки розійшовся б з `roles.ts`.
    assert.deepEqual(availableActions(true), { block: true, plan: true, role: true });
    assert.deepEqual(availableActions(false), { block: true, plan: false, role: false });
  });
});
