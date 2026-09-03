/**
 * Рядок стану доставки в картці каналу: що саме він каже й про який момент.
 *
 * Перевіряється тут не косметика підписів, а три рішення, кожне з яких уже
 * коштувало б помилки на екрані:
 *
 * 1. **Немає доставок — немає рядка.** Щойно підключений канал `last_delivery`
 *    не має взагалі, і це не поломка. Компонент, який намалював би тут
 *    «стан невідомий» чи `undefined`, лякав би на порожньому місці.
 * 2. **У невдалої доставки час бере `attempted_at`.** `sent_at` ставлять у
 *    момент успіху, тож у `failed` він завжди порожній — і рядок «не
 *    доставлено» лишився б без «коли» рівно там, де воно найпотрібніше.
 * 3. **Перелік підписів повний.** `Record` за повним об'єднанням ламає збірку
 *    на новому статусі чи новій причині; ці тести ловлять другу половину —
 *    що жодне зі значень не дає `undefined` у розмітці.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { ChannelDeliveryState, DeliveryFailure, DeliveryStatus } from "@/lib/api/types";
import { describeDelivery } from "@/lib/channels/delivery-state";

const ATTEMPTED = "2026-08-14T09:15:00Z";
const SENT = "2026-08-14T09:15:02Z";

function state(overrides: Partial<ChannelDeliveryState> = {}): ChannelDeliveryState {
  return { status: "sent", failure: null, attempted_at: ATTEMPTED, sent_at: SENT, ...overrides };
}

describe("describeDelivery: канал без доставок", () => {
  test("немає доставок — немає рядка, а не «стан невідомий»", () => {
    assert.equal(describeDelivery(null), null);
  });
});

describe("describeDelivery: успішна доставка", () => {
  test("показує момент доставки, а не постановки в чергу", () => {
    const label = describeDelivery(state());

    assert.ok(label);
    assert.equal(label.iso, SENT);
    assert.equal(label.failed, false);
    assert.equal(label.reason, null);
    assert.match(label.text, /доставлено/);
  });
});

describe("describeDelivery: невдала доставка", () => {
  test("час бере з attempted_at — у failed sent_at завжди порожній", () => {
    const label = describeDelivery(
      state({ status: "failed", failure: "send_failed", sent_at: null }),
    );

    assert.ok(label);
    assert.equal(label.iso, ATTEMPTED, "інакше рядок «не доставлено» був би без «коли»");
    assert.equal(label.failed, true);
  });

  test("причина невдачі — словами, а не кодом", () => {
    const label = describeDelivery(
      state({ status: "failed", failure: "send_failed", sent_at: null }),
    );

    assert.ok(label);
    assert.ok(label.reason);
    assert.doesNotMatch(label.reason, /send_failed/, "код бекенда людині нічого не каже");
  });

  test("тексту помилки в стані немає — його не віддає й API", () => {
    // Захист від спокуси дописати сюди `error`: у колонці лежить сира
    // відповідь чужого сервісу, і назовні вона не йде (`ChannelDeliveryState`).
    assert.ok(!("error" in state({ status: "failed", failure: "send_failed", sent_at: null })));
  });
});

describe("describeDelivery: доставка в черзі", () => {
  test("pending читається як «ще не пробували», без причини невдачі", () => {
    const label = describeDelivery(state({ status: "pending", sent_at: null }));

    assert.ok(label);
    assert.equal(label.iso, ATTEMPTED);
    assert.equal(label.failed, false, "у черзі — це не помилка й не має бути червоним");
    assert.equal(label.reason, null);
  });
});

describe("describeDelivery: перелік підписів повний", () => {
  const STATUSES: DeliveryStatus[] = ["pending", "sent", "failed"];
  const FAILURES: DeliveryFailure[] = ["no_channel", "send_failed"];

  test("кожен статус має підпис", () => {
    for (const status of STATUSES) {
      const label = describeDelivery(state({ status }));
      assert.ok(label?.text, `статус ${status} лишився без підпису`);
    }
  });

  test("кожна причина невдачі має підпис", () => {
    for (const failure of FAILURES) {
      const label = describeDelivery(state({ status: "failed", failure, sent_at: null }));
      assert.ok(label?.reason, `причина ${failure} лишилася без підпису`);
    }
  });
});
