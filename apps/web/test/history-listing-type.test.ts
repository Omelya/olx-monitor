/**
 * Вкладки історії по типу оголошення: авто, квартири, інше.
 *
 * 🔴 Головне, що тут зафіксовано, — **дві осі не склеєні**. Чипси
 * (`HISTORY_VIEWS`) відбирають події, вкладки — товар, і вони мусять
 * поєднуватись: «авто, у яких упала ціна» — законний запит. Тому `listingType`
 * навмисно не входить у `Narrowing`, і найдорожчий тест тут — той, що клік по
 * чипсу не скидає вибрану вкладку. Якби `listingType` туди потрапив,
 * `viewHref()` тихо обнуляв би її, і людина не змогла б звузити авто до
 * подешевшалих.
 *
 * ⚠️ Усе, що приходить у `searchParams`, — ввід користувача: `?listing_type=;
 * drop table` має дати повну історію, а не 422 від бекенда.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  activeListingTypeId,
  EMPTY_QUERY,
  historyHref,
  HISTORY_VIEWS,
  isNarrowed,
  LISTING_TYPE_TABS,
  listingTypeHref,
  parseHistoryQuery,
  viewHref,
} from "@/lib/notifications/params";

describe("Розбір параметра типу оголошення", () => {
  test("порожня адреса дає порожній запит", () => {
    assert.deepEqual(parseHistoryQuery({}), EMPTY_QUERY);
  });

  test("кожне дозволене значення проходить", () => {
    for (const kind of ["car", "apartment", "other"] as const) {
      assert.equal(parseHistoryQuery({ listing_type: kind }).listingType, kind);
    }
  });

  test("сміття мовчки відкидається, а не валить сторінку", () => {
    assert.equal(parseHistoryQuery({ listing_type: "; drop table" }).listingType, null);
    assert.equal(parseHistoryQuery({ listing_type: "CAR" }).listingType, null);
    assert.equal(parseHistoryQuery({ listing_type: "" }).listingType, null);
    assert.equal(parseHistoryQuery({ listing_type: "flat" }).listingType, null);
  });

  test("масив у параметрі — беремо перше значення", () => {
    assert.equal(parseHistoryQuery({ listing_type: ["car", "other"] }).listingType, "car");
  });

  test("вибрана вкладка звужує вибірку", () => {
    assert.equal(isNarrowed({ ...EMPTY_QUERY, listingType: "car" }), true);
    assert.equal(isNarrowed(EMPTY_QUERY), false);
  });
});

describe("Збірка адреси з типом оголошення", () => {
  test("тип потрапляє в адресу під тим самим іменем, що в API", () => {
    assert.equal(
      historyHref({ ...EMPTY_QUERY, listingType: "apartment" }),
      "/history?listing_type=apartment",
    );
  });

  test("«Усі» не лишає параметра в адресі", () => {
    assert.equal(listingTypeHref({ ...EMPTY_QUERY, listingType: "car" }, null), "/history");
  });

  test("перемикання вкладки скидає сторінку, але лишає фільтр і зріз", () => {
    const query = {
      ...EMPTY_QUERY,
      filterId: 7,
      type: "price_drop" as const,
      offset: 40,
      listingType: "other" as const,
    };
    const href = listingTypeHref(query, "car");
    const params = new URLSearchParams(href.split("?")[1]);

    assert.equal(params.get("listing_type"), "car");
    assert.equal(params.get("filter_id"), "7");
    assert.equal(params.get("type"), "price_drop");
    assert.equal(params.get("offset"), null, "зсув мусить скидатися");
  });
});

describe("Вкладки й чипси — це дві різні осі", () => {
  test("🔴 клік по чипсу не скидає вибрану вкладку", () => {
    const query = { ...EMPTY_QUERY, listingType: "car" as const };
    const priceDrop = HISTORY_VIEWS.find((view) => view.id === "price_drop");
    assert.ok(priceDrop, "чипс «Ціна впала» зник — тест утратив сенс");

    const href = viewHref(query, priceDrop);
    const params = new URLSearchParams(href.split("?")[1]);

    assert.equal(
      params.get("listing_type"),
      "car",
      "вкладка злетіла від кліку по чипсу — `listingType` потрапив у `Narrowing`",
    );
    assert.equal(params.get("type"), "price_drop");
  });

  test("вибір вкладки не скидає зріз події", () => {
    const query = { ...EMPTY_QUERY, type: "price_drop" as const };
    const params = new URLSearchParams(listingTypeHref(query, "car").split("?")[1]);

    assert.equal(params.get("type"), "price_drop");
    assert.equal(params.get("listing_type"), "car");
  });
});

describe("Перелік вкладок", () => {
  test("рівно чотири: «Усі» плюс три типи", () => {
    assert.equal(LISTING_TYPE_TABS.length, 4);
    assert.deepEqual(
      LISTING_TYPE_TABS.map((tab) => tab.listingType),
      [null, "car", "apartment", "other"],
    );
  });

  test("підписи не повторюються й не порожні", () => {
    const labels = LISTING_TYPE_TABS.map((tab) => tab.label);
    assert.equal(new Set(labels).size, labels.length, "дві вкладки з однаковим підписом");
    for (const label of labels) {
      assert.match(label, /[а-яіїєґ]/i, `підпис «${label}» без кирилиці`);
    }
  });

  test("підсвічується та вкладка, що в адресі; без параметра — «Усі»", () => {
    assert.equal(activeListingTypeId(EMPTY_QUERY), "all");
    assert.equal(activeListingTypeId({ ...EMPTY_QUERY, listingType: "apartment" }), "apartment");
  });

  test("кожна вкладка веде на адресу, з якої розбір дає її ж", () => {
    for (const tab of LISTING_TYPE_TABS) {
      const href = listingTypeHref(EMPTY_QUERY, tab.listingType);
      const search = href.split("?")[1] ?? "";
      const params = Object.fromEntries(new URLSearchParams(search));

      assert.equal(parseHistoryQuery(params).listingType, tab.listingType, tab.id);
    }
  });
});
