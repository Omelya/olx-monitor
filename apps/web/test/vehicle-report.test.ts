/**
 * Звіт про авто: чи не каже панель більше, ніж знають дані.
 *
 * 🔴 **Головний тест цього файлу — «`not_found` не містить слів про чистоту».**
 * `not_found` означає рівно одне: після 2021 року авто не перереєстровували.
 * Це найнебезпечніший текст усієї фічі, бо спокуса написати на цьому місці
 * «перевірку пройдено» велика, а різниця між «записів немає» і «проблем
 * немає» — це різниця між довідкою й брехнею. Тест нижче — сторож проти
 * наступного, хто «покращить» формулювання.
 *
 * Решта перевірок — про ті самі способи збрехати мовчанням, що й у
 * `price-benchmark.test.ts`: зрівняти «не перевіряли» з «перевірили й чисто»
 * (`wanted: unknown`), сказати «власників» там, де дані дають лише «дій», і
 * показати розбіжність там, де насправді один бік просто промовчав.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type {
  RegistryAction,
  VehicleReportRead,
  VehicleReportStatus,
  WantedVerdict,
} from "@/lib/api/types";
import {
  actionGroupLabel,
  actionName,
  attributeRows,
  formatRegistryDate,
  freshnessText,
  hasRegistryData,
  mismatchSummary,
  MISSING_DATA_NOTE,
  ownerChangesText,
  SCRAPPED_NOTE,
  statusText,
  wantedText,
} from "@/lib/listings/vehicle-report";

/** Відповідь із прикладу в контракті — від неї відхиляємося в кожному тесті. */
function report(overrides: Partial<VehicleReportRead> = {}): VehicleReportRead {
  return {
    status: "found",
    vin: "WVWZZZ1JZ3W386752",
    registry: {
      brand: "VOLKSWAGEN",
      model: "PASSAT",
      make_year: 2008,
      color: "СІРИЙ",
      body: "УНІВЕРСАЛ",
      fuel: "ДИЗЕЛЬНЕ",
      capacity: 1968,
    },
    listing: {
      brand: "Volkswagen",
      model: "Passat",
      make_year: 2008,
      color: null,
      body: null,
      fuel: "ДИЗЕЛЬНЕ",
      capacity: null,
    },
    registry_actions: [],
    owner_changes_since_2021: 1,
    scrapped: false,
    wanted: "not_wanted",
    registry_updated_at: "2026-08-30T00:00:00Z",
    imported_at: "2026-09-10T02:15:00Z",
    // Аукціонний блок приходить **завжди** — навіть порожнім. Його власні
    // тексти перевіряє `auction-report.test.ts`; тут він лише має бути.
    auction: { status: "no_data", lots: [], attribution: "bidfax.info" },
    attribution: "Дані реєстру МВС України (CC BY 4.0)",
    ...overrides,
  };
}

function action(overrides: Partial<RegistryAction> = {}): RegistryAction {
  return {
    registered_on: "2023-04-17",
    oper_code: 315,
    name: "ПЕРЕРЕЄСТРАЦІЯ ТЗ НА НОВ. ВЛАСН.",
    group: "owner_change",
    ...overrides,
  };
}

/** Усі п'ять станів контракту — перелік мусить лишатися повним. */
const ALL_STATUSES: VehicleReportStatus[] = [
  "no_vin",
  "invalid_vin",
  "not_a_vehicle",
  "not_found",
  "found",
];

const ALL_VERDICTS: WantedVerdict[] = ["wanted", "not_wanted", "unknown"];

describe("стан звіту", () => {
  test("кожен із п'яти станів має власний непорожній текст", () => {
    for (const status of ALL_STATUSES) {
      const text = statusText(status);
      assert.ok(text.headline.length > 0, `${status}: порожній заголовок`);
      assert.ok(text.body.length > 0, `${status}: порожнє пояснення`);
    }
  });

  test("тексти станів не повторюють один одного", () => {
    const headlines = new Set(ALL_STATUSES.map((status) => statusText(status).headline));
    assert.equal(headlines.size, ALL_STATUSES.length);
  });

  test("no_vin каже, що VIN не вказав продавець, і не звучить як помилка", () => {
    const text = statusText("no_vin");
    assert.match(text.headline, /VIN/);
    assert.doesNotMatch(`${text.headline} ${text.body}`, /помилк|збій|не вдалося/i);
  });

  test("invalid_vin пояснює, що саме не так, і не звинувачує авто", () => {
    const text = statusText("invalid_vin");
    assert.match(text.body, /17/);
  });

  test("not_a_vehicle не вдає, що щось шукали", () => {
    const text = statusText("not_a_vehicle");
    assert.match(`${text.headline} ${text.body}`, /не про авто|легков/i);
  });

  test("found не обіцяє повної історії авто", () => {
    const text = statusText("found");
    assert.match(text.body, /2021/);
    assert.doesNotMatch(text.body, /повна історія(?! авто: раніших)/);
  });

  /**
   * 🔴 Сторож головного тексту фічі. `not_found` — це «у реєстрі немає», а не
   * «з авто все гаразд», і жодне слово класу «чисте / без проблем / перевірку
   * пройдено» тут з'явитися не може.
   */
  test("not_found не містить жодного слова про «чисте» авто", () => {
    const text = statusText("not_found");
    const whole = `${text.headline} ${text.body}`;
    assert.doesNotMatch(whole, /чист/i);
    assert.doesNotMatch(whole, /без проблем/i);
    assert.doesNotMatch(whole, /перевірк\w* пройден/i);
    assert.doesNotMatch(whole, /усе гаразд(?! ?\.)/i);
    assert.doesNotMatch(whole, /все добре/i);
    assert.doesNotMatch(whole, /не в розшуку/i);
  });

  test("not_found називає 2021 рік і пояснює, чому запису немає", () => {
    const text = statusText("not_found");
    assert.match(text.body, /2021/);
    // Спростування йде першим реченням, а не десь у хвості абзацу.
    assert.match(text.body.slice(0, 80), /не означає/);
  });

  test("not_found не малюється зеленим", () => {
    assert.notEqual(statusText("not_found").tone, "ok");
  });
});

describe("вердикт розшуку", () => {
  test("кожен із трьох станів має власний текст", () => {
    const headlines = new Set(ALL_VERDICTS.map((verdict) => wantedText(verdict).headline));
    assert.equal(headlines.size, ALL_VERDICTS.length);
    for (const verdict of ALL_VERDICTS) {
      assert.ok(wantedText(verdict).body.length > 0, `${verdict}: порожнє пояснення`);
    }
  });

  test("wanted — найгучніший тон панелі", () => {
    assert.equal(wantedText("wanted").tone, "alert");
    assert.match(wantedText("wanted").body, /розшук/i);
  });

  test("not_wanted каже про наявний знімок, а не про вічну гарантію", () => {
    const text = wantedText("not_wanted");
    assert.equal(text.tone, "ok");
    assert.match(text.body, /знімок/i);
  });

  /** 🔴 «Не перевіряли» ≠ «не в розшуку». Різні твердження — різні тексти й тони. */
  test("unknown не видає себе за «не в розшуку»", () => {
    const text = wantedText("unknown");
    assert.notEqual(text.tone, "ok");
    assert.notEqual(text.headline, wantedText("not_wanted").headline);
    assert.match(text.body, /не «не в розшуку»|не перевіряли|не стверджуємо/i);
  });
});

describe("лічильник дій зі зміною власника", () => {
  test("говорить про дії в реєстрі, а не про власників авто", () => {
    const text = ownerChangesText(3)!;
    assert.match(text, /2021/);
    assert.match(text, /власника/);
    assert.doesNotMatch(text, /мало \d+ власник/);
    assert.doesNotMatch(text, /^У авто було/);
  });

  test("відмінює число українською", () => {
    assert.match(ownerChangesText(1)!, /1 дія зі зміною власника/);
    assert.match(ownerChangesText(2)!, /2 дії зі змінами власника/);
    assert.match(ownerChangesText(5)!, /5 дій зі змінами власника/);
  });

  test("нуль — це відповідь, а не порожнеча", () => {
    const text = ownerChangesText(0)!;
    assert.match(text, /жодної/);
    assert.match(text, /2021/);
  });

  test("null — рядка немає взагалі, а не «0»", () => {
    assert.equal(ownerChangesText(null), null);
    assert.equal(ownerChangesText(undefined), null);
  });
});

describe("вибракування", () => {
  test("сказано словами, а не кодом операції", () => {
    assert.match(SCRAPPED_NOTE, /вибракуван/i);
    assert.doesNotMatch(SCRAPPED_NOTE, /540/);
  });
});

describe("назва реєстраційної дії", () => {
  test("невідомий код — нейтральні слова, а не число й не порожнеча", () => {
    const name = actionName(action({ name: null, group: "unknown", oper_code: 999 }));
    assert.equal(name, "інша реєстраційна дія");
    assert.doesNotMatch(name, /999/);
  });

  test("порожній рядок у назві прирівнюється до відсутньої", () => {
    assert.equal(actionName(action({ name: "   " })), "інша реєстраційна дія");
  });

  test("капслок із реєстру пом'якшується, але слова не міняються", () => {
    const name = actionName(action({ name: "ПЕРЕРЕЄСТРАЦІЯ ТЗ" }));
    assert.equal(name, "Перереєстрація тз");
  });

  test("ярлик групи є там, де він щось додає, і мовчить там, де ні", () => {
    assert.equal(actionGroupLabel("owner_change"), "зміна власника");
    assert.equal(actionGroupLabel("deregistration"), "зняття з обліку");
    assert.equal(actionGroupLabel("unknown"), null);
    assert.equal(actionGroupLabel("technical"), null);
  });
});

describe("дата реєстраційної дії", () => {
  test("календарна дата без вигаданої години", () => {
    const text = formatRegistryDate("2023-04-17");
    assert.match(text, /2023/);
    assert.doesNotMatch(text, /00:00/);
  });

  test("сміття не валить рендер", () => {
    assert.equal(formatRegistryDate("не дата"), "—");
  });
});

describe("звірка «реєстр проти оголошення»", () => {
  test("різниця в регістрі — не розбіжність", () => {
    const rows = attributeRows(report());
    const brand = rows.find((row) => row.key === "brand")!;
    assert.equal(brand.mismatch, false);
  });

  test("різний рік — розбіжність, і вона названа", () => {
    const rows = attributeRows(report({ listing: { ...report().listing, make_year: 2010 } }));
    const year = rows.find((row) => row.key === "make_year")!;
    assert.equal(year.mismatch, true);
    assert.match(mismatchSummary(rows)!, /1 розбіжність/);
  });

  /**
   * `fuel` — виняток, і єдиний: обидва боки там закриті переліки, тож
   * «ДИЗЕЛЬНЕ» і «дизель» зводяться поіменно через `FUEL_SYNONYMS`, а не
   * вгадуються за формою слова. Хибна тривога тут стояла б поряд зі
   * справжніми («реєстр каже 2008, продавець каже 2010») і знецінювала їх.
   */
  test("те саме пальне різними словами — не розбіжність", () => {
    const rows = attributeRows(report({ listing: { ...report().listing, fuel: "дизель" } }));
    assert.equal(rows.find((row) => row.key === "fuel")!.mismatch, false);
  });

  /**
   * ⚠️ Але синоніми — це саме перелік точних пар, а не зведення «схожого».
   * «БЕНЗИН» і «Газ / бензин» — різне пальне, і мовчки зрівняти їх означало б
   * приховати від покупця встановлене ГБО.
   */
  test("близьке, але не те саме пальне лишається розбіжністю", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, fuel: "БЕНЗИН" },
        listing: { ...report().listing, fuel: "Газ / бензин" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "fuel")!.mismatch, true);
  });

  /**
   * ⚠️ Поза `fuel` нормалізується лише регістр і пробіли. Це сторож проти
   * спокуси «покращити» звірку: краще зайвий раз показати різницю, ніж мовчки
   * прирівняти «СІРИЙ» до «сірий металік».
   */
  test("різні слова в полі з вільним текстом лишаються розбіжністю", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, color: "СІРИЙ" },
        listing: { ...report().listing, color: "сірий металік" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "color")!.mismatch, true);
  });

  test("дві розбіжності відмінюються як дві", () => {
    const rows = attributeRows(
      report({ listing: { ...report().listing, make_year: 2010, fuel: "бензин" } }),
    );
    assert.match(mismatchSummary(rows)!, /2 розбіжності/);
  });

  test("мовчання одного боку — не розбіжність", () => {
    const rows = attributeRows(report());
    const color = rows.find((row) => row.key === "color")!;
    assert.equal(color.registry, "СІРИЙ");
    assert.equal(color.listing, null);
    assert.equal(color.mismatch, false);
    assert.equal(mismatchSummary(rows), null);
  });

  test("рядок, де мовчать обидва боки, не малюється взагалі", () => {
    const rows = attributeRows(
      report({
        registry: { brand: "BMW" },
        listing: { brand: "BMW" },
      }),
    );
    assert.deepEqual(
      rows.map((row) => row.key),
      ["brand"],
    );
  });

  test("об'єм двигуна підписано в см³, а не в літрах", () => {
    const rows = attributeRows(report());
    const capacity = rows.find((row) => row.key === "capacity")!;
    assert.equal(capacity.registry, "1968 см³");
    assert.doesNotMatch(capacity.registry!, /л\b/);
  });

  test("без записів у реєстрі таблиці звірки немає", () => {
    assert.equal(hasRegistryData(report({ status: "not_found" })), false);
    assert.equal(hasRegistryData(report({ status: "no_vin" })), false);
    assert.equal(hasRegistryData(report()), true);
  });
});

describe("свіжість і джерело", () => {
  test("ніколи не каже «актуально на сьогодні» і називає лаг", () => {
    const lines = freshnessText(report());
    const whole = lines.join(" ");
    assert.doesNotMatch(whole, /актуальн\w* на сьогодні/i);
    assert.match(whole, /11 днів/);
  });

  test("без дат — і застереження теж немає", () => {
    const lines = freshnessText(report({ registry_updated_at: null, imported_at: null }));
    assert.deepEqual(lines, []);
  });
});

describe("чого в панелі немає", () => {
  test("пробіг і ДТП названі вголос, разом із причиною", () => {
    assert.match(MISSING_DATA_NOTE, /пробіг/i);
    assert.match(MISSING_DATA_NOTE, /ДТП/);
    assert.match(MISSING_DATA_NOTE, /безкоштовн/i);
  });
});
