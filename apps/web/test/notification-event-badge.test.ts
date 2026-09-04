/**
 * Бейдж події в історії — і фільтр, який мусить приймати всі типи.
 *
 * 🔴 **Головне тут — що жоден тип події не показується як «Знайдено нове», не
 * будучи ним.** Ця помилка сталася в цьому місці **двічі**: спершу чотири типи
 * подій стеження малювалися новинкою, потім — `cheap_price`. Обидва рази
 * захистом вважався `switch` із `default`, який повертав валідний гарний бейдж
 * «Знайдено нове», тобто не падав в очі, а рівно навпаки.
 *
 * Тепер гейт механічний (`Record<NotificationType, …>` ламає `pnpm
 * typecheck`), а тести нижче ловлять інший бік тієї ж помилки: не «тип
 * забули», а «типу дали чужий текст».
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { NotificationType } from "@/lib/api/types";
import { EVENT_BADGES, eventBadgeText } from "@/lib/notifications/event-badge";
import { HISTORY_VIEWS, parseHistoryQuery } from "@/lib/notifications/params";

/** Усі сім типів події — рівно ті, що в `NotificationType`. */
const ALL_TYPES = Object.keys(EVENT_BADGES) as NotificationType[];

describe("бейдж події", () => {
  test("описані всі сім типів події", () => {
    assert.equal(ALL_TYPES.length, 7);
    for (const type of ALL_TYPES) {
      assert.ok(EVENT_BADGES[type].label.length > 0, `порожній підпис у ${type}`);
    }
  });

  test("«Знайдено нове» дістається рівно одному типу", () => {
    const asNew = ALL_TYPES.filter((type) => EVENT_BADGES[type].label === "Знайдено нове");
    assert.deepEqual(asNew, ["new_listing"]);
  });

  test("підписи не повторюються між типами", () => {
    const labels = ALL_TYPES.map((type) => EVENT_BADGES[type].label);
    assert.equal(new Set(labels).size, labels.length);
  });

  describe("cheap_price говорить про ринок, а не про час", () => {
    const { label } = EVENT_BADGES.cheap_price;

    test("узгоджений з бекендом дослівно", () => {
      // Той самий рядок, що в `_TITLES` і `cheap_price_notice()`
      // (`apps/api/app/notifications/events.py`). Третього формулювання того
      // самого твердження в сервісі бути не повинно.
      assert.equal(label, "Дешевше за типову ціну");
    });

    test("не плутається з падінням ціни", () => {
      // 🔴 «Ціна впала» — зміна **в часі**, і це вже зайнято типом
      // `price_drop`. Сплутати їх означало б зробити історію оманливою вдруге,
      // лише інакше.
      assert.notEqual(label, EVENT_BADGES.price_drop.label);
      assert.ok(!label.includes("впала"), "текст про час, а не про ринок");
      assert.ok(!label.includes("знизилась"), "текст про час, а не про ринок");
      assert.ok(label.includes("типову"), "текст мусить називати порівняння з сегментом");
    });
  });

  describe("напрямок у price_change", () => {
    test("без напрямку — нейтральний підпис, а не вигаданий", () => {
      assert.equal(eventBadgeText("price_change", null).label, "Ціна змінилася");
    });

    test("напрямок міняє підпис і тон", () => {
      assert.equal(eventBadgeText("price_change", true).label, "Ціна зросла");
      assert.equal(eventBadgeText("price_change", false).label, "Ціна впала");
      assert.notEqual(
        eventBadgeText("price_change", true).tone,
        eventBadgeText("price_change", false).tone,
      );
    });

    test("решті типів напрямок нічого не міняє", () => {
      for (const type of ALL_TYPES.filter((candidate) => candidate !== "price_change")) {
        assert.deepEqual(eventBadgeText(type, true), EVENT_BADGES[type], type);
        assert.deepEqual(eventBadgeText(type, false), EVENT_BADGES[type], type);
      }
    });
  });
});

describe("фільтр історії за типом події", () => {
  test("cheap_price приймається, а не відкидається мовчки", () => {
    // Саме це й було зламано: `?type=cheap_price` мовчки відкидався й
    // показував повну історію замість зрізу за новим типом.
    assert.equal(parseHistoryQuery({ type: "cheap_price" }).type, "cheap_price");
  });

  test("приймаються всі сім типів", () => {
    for (const type of ALL_TYPES) {
      assert.equal(parseHistoryQuery({ type }).type, type, `${type} відкинуто`);
    }
  });

  test("сміття так само відкидається", () => {
    assert.equal(parseHistoryQuery({ type: "; drop table" }).type, null);
    assert.equal(parseHistoryQuery({ type: "CHEAP_PRICE" }).type, null);
  });

  test("у cheap_price є свій чипс, і він звужує саме за типом", () => {
    const view = HISTORY_VIEWS.find((candidate) => candidate.id === "cheap_price");
    assert.ok(view, "чипса немає — зріз недосяжний з інтерфейсу");
    assert.equal(view.type, "cheap_price");
    assert.equal(view.listingStatus, null);
    assert.equal(view.changed, null);
  });

  test("підпис чипса не збігається з сусіднім «Ціна впала»", () => {
    const labels = HISTORY_VIEWS.map((view) => view.label);
    assert.equal(new Set(labels).size, labels.length, "два чипси з однаковим підписом");
  });
});
