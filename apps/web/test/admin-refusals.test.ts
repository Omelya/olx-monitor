/**
 * Коди відмов бекенда → текст, що пояснює правило.
 *
 * 🔴 Це єдине місце застосунку, де ми **не** показуємо `message` з відповіді
 * як є, і причина конкретна: ці п'ять відмов означають не помилку у введених
 * даних, а **правило будови сервісу**. «Собі роль не міняють» без пояснення
 * «інакше суперадмін, який знизив собі роль, не зможе це відкотити» читається
 * як каприз інтерфейсу, і людина йде шукати обхід замість того, щоб покликати
 * колегу.
 *
 * 🔴 Окремо зафіксовано, що **невідомий код не губиться**: текст бекенда
 * проїжджає далі як є. Мовчазне «щось пішло не так» на новому коді відмови —
 * це рівно та поломка, через яку інтерфейс перестає пояснювати найважливіше
 * саме тоді, коли бекенд додав нове правило.
 *
 * ⚠️ Коди звірені з `app/services/user_admin.py` і `app/services/roles.py`, а
 * не з опису задачі: там вони скорочені (`moderator_target`, `not_superadmin`).
 * Обидва написання лишаються в таблиці — саме це тут і перевіряється.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { isKnownRefusal, refusalCopy } from "@/lib/admin/refusals";

/** Коди, які бекенд справді віддає (звірено з кодом сервісів). */
const BACKEND_CODES = [
  "self_block",
  "moderator_cannot_block_admin",
  "self_role_change",
  "last_superadmin",
  "superadmin_required",
];

describe("Розбір відмов адмінських дій", () => {
  test("кожен код бекенда має і текст, і пояснення причини", () => {
    for (const code of BACKEND_CODES) {
      const copy = refusalCopy({ code, message: "текст бекенда" });

      assert.notEqual(copy.message, "текст бекенда", `код ${code} лишився без власного тексту`);
      // Саме `hint` і є тим, чого немає в конверті помилки: правило без
      // причини — це вимога, з якою нічого не зробиш.
      assert.ok(copy.hint, `код ${code} лишився без пояснення причини`);
    }
  });

  test("себе заблокувати не можна — і сказано, чому", () => {
    const copy = refusalCopy({ code: "self_block", message: "…" });

    assert.match(copy.message, /[Сс]ебе/);
    assert.match(copy.hint ?? "", /не могла увійти|не може увійти|розблокувати/);
  });

  test("скорочені коди з опису задачі ведуть до того самого тексту", () => {
    // Розбіжність між документом і кодом коштує один рядок у таблиці — і
    // мовчазне «щось пішло не так», якщо цього рядка немає.
    assert.deepEqual(
      refusalCopy({ code: "moderator_target", message: "…" }),
      refusalCopy({ code: "moderator_cannot_block_admin", message: "…" }),
    );
    assert.deepEqual(
      refusalCopy({ code: "not_superadmin", message: "…" }),
      refusalCopy({ code: "superadmin_required", message: "…" }),
    );
  });

  test("невідомий код віддає текст бекенда, а не «щось пішло не так»", () => {
    const copy = refusalCopy({ code: "brand_new_rule", message: "Так робити не можна" });

    assert.equal(copy.message, "Так робити не можна");
    // Пояснення немає й вигадувати його нема з чого: підказка не про ту
    // відмову гірша за її відсутність.
    assert.equal(copy.hint, null);
    assert.equal(isKnownRefusal("brand_new_rule"), false);
  });
});
