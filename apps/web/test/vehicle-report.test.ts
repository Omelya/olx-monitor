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
 *
 * ⚠️ Відколи порожні стани згортаються в один рядок (задача #974), той самий
 * сторож стоїть і над `collapsedText` — і стоїть суворіше. Розгорнутий текст
 * має абзац, щоб себе пояснити; згорнутий має одне речення, яке більшість
 * людей і побачить замість усієї панелі, тож кожне слово в ньому важить
 * більше. Усі заборони, накладені на `STATUS_TEXT.not_found`, накладені й на
 * `collapsedText("not_found")`.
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
  collapsedSummary,
  collapsedText,
  formatRegistryDate,
  FRESHNESS_HEADING,
  FRESHNESS_HINT_LABEL,
  freshnessText,
  hasRegistryData,
  mismatchSummary,
  ownerChangesText,
  SCRAPPED_NOTE,
  shouldPinCollapsedSignal,
  shouldRenderPanel,
  shouldShowAttribution,
  shouldShowFullPanel,
  statusText,
  WANTED_UNKNOWN_LINE,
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
   *
   * ⚠️ Закінчення слів перелічені класом `[а-яіїєґ]`, а не `\w`. `\w` у
   * JS-регулярках — це `[A-Za-z0-9_]` і кирилиці не покриває взагалі, тож
   * `/перевірк\w* пройден/` не збігається навіть із «перевірку пройдено» —
   * сторож стояв, нічого не стороживши. Тут це особливо підступно: усі
   * перевірки нижче — `doesNotMatch`, тобто мертвий шаблон завжди зелений.
   */
  test("not_found не містить жодного слова про «чисте» авто", () => {
    const text = statusText("not_found");
    const whole = `${text.headline} ${text.body}`;
    assert.doesNotMatch(whole, /чист/i);
    assert.doesNotMatch(whole, /без проблем/i);
    assert.doesNotMatch(whole, /перевірк[а-яіїєґ]* пройден/i);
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
   * 🔴 Скарга, з якої почалась задача #1056: «є проблема із порівнянням по
   * універсал». Тип кузова в нас **є** з обох боків, але OLX пише лейбл
   * `Унiверсал` із **латинською `i`** (U+0069) замість кириличної `і`
   * (U+0456) — так лежить у `listings.raw` в усіх 6859 таких оголошень. Око
   * різниці не бачить, `toLocaleLowerCase` її не лікує, і звірка показувала
   * хибну розбіжність проти «УНІВЕРСАЛ» з реєстру.
   *
   * Рядок навмисно записаний через `i`: інакше правка редактора або
   * автоформатер мовчки замінили б літеру на кириличну й тест став би
   * вічно зеленим, перевіряючи не те.
   */
  test("універсал із латинською «i» від OLX — не розбіжність", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, body: "УНІВЕРСАЛ" },
        listing: { ...report().listing, body: "Унiверсал" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "body")!.mismatch, false);
  });

  /** Звичайний збіг кузова регістром — щоб правка не зламала простий випадок. */
  test("той самий кузов різним регістром — не розбіжність", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, body: "ХЕТЧБЕК" },
        listing: { ...report().listing, body: "Хетчбек" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "body")!.mismatch, false);
  });

  /**
   * МВС пише «ПОЗАШЛЯХОВИК», OLX звів позашляховик і кросовер в одне значення
   * «Позашляховик / Кросовер». Це те саме авто, тож не розбіжність.
   */
  test("позашляховик проти «Позашляховик / Кросовер» — не розбіжність", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, body: "ПОЗАШЛЯХОВИК" },
        listing: { ...report().listing, body: "Позашляховик / Кросовер" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "body")!.mismatch, false);
  });

  /**
   * ⚠️ Але й для кузова синоніми — це перелік точних пар, а не зведення
   * «схожого». «Мінівен» і «Легковий фургон (до 1,5 т)» — різні кузови, і
   * OLX їх розрізняє окремими значеннями. Мовчки зрівняти їх означало б
   * сховати від покупця різницю, яку він мав побачити.
   */
  test("близький, але не той самий кузов лишається розбіжністю", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, body: "МІНІВЕН" },
        listing: { ...report().listing, body: "Легковий фургон (до 1,5 т)" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "body")!.mismatch, true);
  });

  /** Незнайомий кузов лишається собою й чесно показує розбіжність. */
  test("невідомий кузов не зводиться ні з чим", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, body: "ФУРГОН" },
        listing: { ...report().listing, body: "Седан" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "body")!.mismatch, true);
  });

  /**
   * 🔴 Згортання гомогліфів не сміє зблизити два справді різні значення.
   * Транслітерована марка відрізняється приголосними, у яких гомогліфа немає
   * («мазда» проти «mazda»), тож згортання її не зрівняє.
   */
  test("згортання латиниці не зрівнює транслітеровану марку з кириличною", () => {
    const rows = attributeRows(
      report({
        registry: { ...report().registry, brand: "МАЗДА" },
        listing: { ...report().listing, brand: "Mazda" },
      }),
    );
    assert.equal(rows.find((row) => row.key === "brand")!.mismatch, true);
  });

  /**
   * ⚠️ Поза `fuel` і `body` нормалізується лише регістр, пробіли й гомогліфи.
   * Це сторож проти спокуси «покращити» звірку: краще зайвий раз показати
   * різницю, ніж мовчки прирівняти «СІРИЙ» до «сірий металік».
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
    assert.doesNotMatch(whole, /актуальн[а-яіїєґ]* на сьогодні/i);
    assert.match(whole, /11 днів/);
  });

  test("без дат — і застереження теж немає", () => {
    const lines = freshnessText(report({ registry_updated_at: null, imported_at: null }));
    assert.deepEqual(lines, []);
  });
});

/**
 * 🔴 Згорнутий стан — те, що замість усієї панелі побачать чотири людини з
 * п'яти. Один рядок замість трьох врізок (задача #974), і саме тому всі
 * заборони, що діяли на довгі тексти, діють тут теж — а кілька й суворіші.
 */
describe("згорнутий стан панелі", () => {
  /**
   * Три стани, у яких панель згортається в рядок.
   *
   * `found` сюди не входить, бо в ньому є що показати; `not_a_vehicle` — бо в
   * ньому панелі немає взагалі (задача #1055), і рядок про квартиру нікуди не
   * потрапив би. Фільтр саме `ALL_STATUSES`, а не власний масив: новий стан
   * контракту мусить приїхати сюди сам, а не бути забутим у другому переліку.
   */
  const COLLAPSED_STATUSES = ALL_STATUSES.filter(
    (status) => status !== "found" && status !== "not_a_vehicle",
  );

  test("кожен порожній стан має власний непорожній рядок", () => {
    for (const status of COLLAPSED_STATUSES) {
      const line = collapsedText(status);
      assert.ok(line !== null, `${status}: рядка немає`);
      assert.ok(line.length > 0, `${status}: порожній рядок`);
    }
  });

  test("рядки не повторюють один одного", () => {
    const lines = new Set(COLLAPSED_STATUSES.map((status) => collapsedText(status)));
    assert.equal(lines.size, COLLAPSED_STATUSES.length);
  });

  /**
   * `found` має розгорнутий вміст, тож згортати його в рядок нема чого;
   * `not_a_vehicle` панелі не має взагалі, тож рядка нема куди подіти. Обидва —
   * `null`, а не `""`: порожній рядок компонент намалював би порожнім абзацом.
   */
  test("found і not_a_vehicle згорнутого рядка не мають узагалі", () => {
    assert.equal(collapsedText("found"), null);
    assert.equal(collapsedText("not_a_vehicle"), null);
  });

  /**
   * Один рядок мусить умістити дві речі: що сталося і чим це обернулося.
   * «VIN не вказано» без другої половини читається як дрібна нестача даних, а
   * не як те, що жодної перевірки не було.
   */
  test("кожен рядок називає не лише причину, а й наслідок", () => {
    for (const status of COLLAPSED_STATUSES) {
      const line = collapsedText(status)!;
      assert.match(
        line,
        /нема за чим|не існує|не значиться/,
        `${status}: сказано, що сталося, але не сказано, що це означає`,
      );
    }
  });

  test("рядок лишається коротким — це його єдина причина існувати", () => {
    for (const status of COLLAPSED_STATUSES) {
      const line = collapsedText(status)!;
      assert.ok(line.length <= 220, `${status}: ${line.length} знаків — це вже абзац`);
    }
  });

  /**
   * 🔴 Той самий сторож, що й над `statusText("not_found")`. Коротший текст —
   * не привід послабити заборону: саме в ньому найлегше «стиснути» пояснення
   * до добрих новин.
   */
  test("not_found не містить жодного слова про «чисте» авто", () => {
    const line = collapsedText("not_found")!;
    assert.doesNotMatch(line, /чист/i);
    assert.doesNotMatch(line, /без проблем/i);
    assert.doesNotMatch(line, /перевірк[а-яіїєґ]* пройден/i);
    assert.doesNotMatch(line, /не в розшуку/i);
    assert.doesNotMatch(line, /юридично прозор/i);
  });

  test("not_found спростовує добру новину першим же, а не в хвості", () => {
    const line = collapsedText("not_found")!;
    assert.match(line, /не означає/);
    assert.match(line, /2021/);
  });

  /**
   * ⚠️ Згорнутий рядок стоїть там, де зникла й аукціонна врізка. Якщо він не
   * назве аукціони, їхнє зникнення стане мовчазним — рівно тим, чого
   * `auction-report.ts` забороняє.
   */
  test("рядки про відсутній VIN називають обидва джерела, які лишилися неперевіреними", () => {
    for (const status of ["no_vin", "invalid_vin"] as const) {
      const line = collapsedText(status)!;
      assert.match(line, /МВС/, `${status}: реєстр не названо`);
      assert.match(line, /аукціон/i, `${status}: аукціони не названо`);
    }
  });

  test("no_vin не звучить як збій і не звинувачує авто", () => {
    const line = collapsedText("no_vin")!;
    assert.match(line, /VIN/);
    assert.doesNotMatch(line, /помилк|збій|не вдалося/i);
  });

  test("invalid_vin пояснює, що саме не так із VIN", () => {
    assert.match(collapsedText("invalid_vin")!, /17/);
  });

  /** Рядки йдуть у JSX як звичайний текст — markdown надрукувався б зірочками. */
  test("у рядках немає markdown-розмітки", () => {
    for (const status of COLLAPSED_STATUSES) {
      assert.doesNotMatch(collapsedText(status)!, /\*\*|__|`/, `${status}: розмітка в тексті`);
    }
  });
});

/**
 * Хто вирішує, чи малювати панель, чи розгортати її і чи показувати атрибуцію.
 * Усі три питання свідомо винесені з JSX: у компоненті їх не видно під
 * розкладкою, а помилка в кожному тиха.
 */
describe("що панель показує, а що згортає", () => {
  /**
   * 🔴 Головний тест задачі #1055, і саме тим, що він перевіряє **обидві**
   * половини межі. Для оголошення про квартиру панелі немає — це рішення
   * власника продукту. Але `no_vin`, `invalid_vin` і `not_found` — авто, де
   * реєстр не мав що сказати, і там панель мусить лишитися: її зникнення
   * прочиталося б як «перевірили, з авто все гаразд». Помилка тут тиха в обидві
   * сторони, тому обидві й перелічені поіменно.
   */
  test("панелі немає лише під not_a_vehicle — решта станів лишається", () => {
    assert.equal(shouldRenderPanel(report({ status: "not_a_vehicle" })), false);
    for (const status of ALL_STATUSES.filter((s) => s !== "not_a_vehicle")) {
      assert.equal(
        shouldRenderPanel(report({ status })),
        true,
        `${status}: панель зникла там, де реєстр просто не мав що сказати`,
      );
    }
  });

  /**
   * ⚠️ «Панелі немає» і «панель є, але в ній один рядок» — різні відповіді, і
   * зрівняти їх найлегше саме тут. Стан, у якому панель зникла, вже не має
   * права заразом вважатися «згорнутим у рядок»: рядок тоді існував би для
   * екрана, на який не потрапляє.
   */
  test("зниклий стан і згорнутий стан не перетинаються", () => {
    for (const status of ALL_STATUSES) {
      const r = report({ status });
      if (!shouldRenderPanel(r)) {
        assert.equal(collapsedText(status), null, `${status}: рядок для панелі, якої немає`);
      } else if (!shouldShowFullPanel(r)) {
        assert.ok(collapsedText(status), `${status}: панель є, а сказати їй нічого`);
      }
    }
  });

  test("розгортається лише found", () => {
    assert.equal(shouldShowFullPanel(report()), true);
    for (const status of ALL_STATUSES.filter((s) => s !== "found")) {
      assert.equal(shouldShowFullPanel(report({ status })), false, `${status} розгорнувся`);
    }
  });

  /**
   * 🔴 CC BY 4.0 вимагає атрибуцію до **показаних** даних. Під згорнутим
   * рядком жодного значення з реєстру на екрані немає, тож підпис там ліцензії
   * не виконує — він лише створює враження, ніби реєстр щось відповів.
   */
  test("атрибуція є там, де є показані дані реєстру, і зникає разом із ними", () => {
    assert.equal(shouldShowAttribution(report()), true);
    for (const status of ALL_STATUSES.filter((s) => s !== "found")) {
      assert.equal(
        shouldShowAttribution(report({ status })),
        false,
        `${status}: атрибуція без показаних даних`,
      );
    }
  });

  /**
   * ⚠️ Сервер віддає `attribution` у всіх п'яти станах, тож покластися на
   * наявність поля означало б показувати підпис рівно там, де він недоречний.
   * Умова — `status`, а не «чи прийшов рядок».
   */
  test("порожня атрибуція не малюється навіть під found", () => {
    assert.equal(shouldShowAttribution(report({ attribution: "   " })), false);
  });
});

/**
 * 🔴 Що не ховається за згортання (задача #1055).
 *
 * Розгорнутий вміст `found` тепер складений за замовчуванням, і це єдине
 * рішення задачі, яке може зробити фічі **гірше**, а не краще: сховати «цей VIN
 * є в реєстрі розшуку» під клік означає сховати рівно те, заради чого панель
 * існує. Тести нижче — сторож саме цього: два негативні сигнали пришпилені, і
 * помилка тут несиметрична, тому «добрі новини» пришпилюватися не мусять.
 */
describe("сигнали, які лишаються видимими в згорнутому стані", () => {
  test("авто в розшуку пришпилене", () => {
    assert.equal(shouldPinCollapsedSignal(report({ wanted: "wanted" })), true);
  });

  test("вибракування пришпилене", () => {
    assert.equal(shouldPinCollapsedSignal(report({ scrapped: true })), true);
  });

  /**
   * ⚠️ Не недогляд, а рішення: не побачити «в розшуку» коштує людині авто, не
   * побачити «не в розшуку» не коштує нічого. `unknown` — тим паче: він нічого
   * не стверджує, і пришпилити його означало б віддати найвидніше місце панелі
   * рядку «ми не перевіряли».
   */
  test("добра новина й «не знаємо» за клік ховаються", () => {
    assert.equal(shouldPinCollapsedSignal(report({ wanted: "not_wanted" })), false);
    assert.equal(shouldPinCollapsedSignal(report({ wanted: "unknown" })), false);
  });

  /** Обидва разом — теж пришпилені, а не «або-або». */
  test("розшук і вибракування разом лишаються обидва", () => {
    assert.equal(shouldPinCollapsedSignal(report({ wanted: "wanted", scrapped: true })), true);
  });

  /**
   * 🔴 CC BY 4.0: `attribution` покриває **два** набори — МВС і реєстр розшуку
   * Національної поліції. Пришпилений вердикт розшуку — це показані дані
   * другого з них, тож атрибуція мусить бути там, де він. У компоненті вона
   * тому й малюється поза `<details>`; тут перевіряємо, що `found` із
   * пришпиленим сигналом її не втрачає.
   */
  test("пришпилений сигнал не лишається без атрибуції", () => {
    const pinned = report({ wanted: "wanted" });
    assert.equal(shouldPinCollapsedSignal(pinned), true);
    assert.equal(shouldShowAttribution(pinned), true);
  });
});

/**
 * Підпис на згорнутому заголовку: чи варто клацати.
 *
 * 🔴 `<summary>` без нього — це «Дані про авто ▸» і нічого більше, тобто
 * згортання, що не дає зрозуміти, чи є під ним щось. Саме від цього воно й мало
 * б позбавити.
 */
describe("підпис на згорнутому заголовку", () => {
  test("перелічує числа, а не назви блоків", () => {
    const line = collapsedSummary(2, 5, 3)!;
    assert.match(line, /2 розбіжності/);
    assert.match(line, /5 полів звірки/);
    assert.match(line, /3 реєстраційні дії/);
  });

  /** Розбіжності — перші: це найсильніший привід розгорнути. */
  test("розбіжності стоять першими", () => {
    const line = collapsedSummary(1, 4, 2)!;
    assert.ok(line.indexOf("розбіжність") < line.indexOf("поля звірки"));
  });

  /**
   * 🔴 «0 розбіжностей» у згорнутому заголовку прочиталося б як перевірене «усе
   * збігається» — а таблиця звірки порівнює лише те, що вказали обидва боки.
   */
  test("нуль розбіжностей не згадується взагалі", () => {
    const line = collapsedSummary(0, 5, 3)!;
    assert.doesNotMatch(line, /розбіжн/);
    assert.match(line, /5 полів звірки/);
  });

  test("відмінки узгоджені з числом", () => {
    assert.match(collapsedSummary(1, 1, 1)!, /1 розбіжність, 1 поле звірки, 1 реєстраційна дія/);
    assert.match(collapsedSummary(0, 0, 11)!, /11 реєстраційних дій/);
    assert.match(collapsedSummary(0, 0, 22)!, /22 реєстраційні дії/);
  });

  /** Порожній перелік гірший за відсутній підпис — тому `null`, а не «». */
  test("нема чого лічити — підпису немає", () => {
    assert.equal(collapsedSummary(0, 0, 0), null);
  });

  /** Підпис має вміщатися в рядок заголовка, а не ставати другим абзацом. */
  test("лишається коротким", () => {
    assert.ok(collapsedSummary(7, 7, 99)!.length <= 80);
  });
});

/**
 * Розшук, який не відбувся, одним рядком — коли решта даних реєстру поряд є.
 * 🔴 Скорочується подача, а не твердження: «не перевіряли» тут лишається «не
 * перевіряли».
 */
describe("скорочений рядок про неперевірений розшук", () => {
  test("не видає себе за «не в розшуку»", () => {
    assert.doesNotMatch(WANTED_UNKNOWN_LINE, /не в розшуку(?!»)/);
    assert.doesNotMatch(WANTED_UNKNOWN_LINE, /чист/i);
    assert.doesNotMatch(WANTED_UNKNOWN_LINE, /перевірк[а-яіїєґ]* пройден/i);
  });

  test("прямо каже, що ми нічого не стверджуємо", () => {
    assert.match(WANTED_UNKNOWN_LINE, /не вдалося|не стверджу/i);
    assert.match(WANTED_UNKNOWN_LINE, /розшук/i);
  });

  test("коротший за врізку, яку він заміняє", () => {
    assert.ok(WANTED_UNKNOWN_LINE.length < wantedText("unknown").body.length);
  });

  /** Повний текст нікуди не дівається: він потрібен там, де рядок нема на чому підвісити. */
  test("не заміняє собою повний текст unknown", () => {
    assert.notEqual(WANTED_UNKNOWN_LINE, wantedText("unknown").body);
    assert.ok(wantedText("unknown").body.length > 0);
  });
});

/**
 * Заголовок, за яким шукають підказку про свіжість. Абзац сховано — отже,
 * видимий рядок має сам щось сказати, інакше його ніхто не відкриє.
 *
 * ⚠️ Рядка «Чого в цій панелі немає» разом із `MISSING_DATA_*` більше немає
 * (задача #1055): «у наборі МВС немає колонки пробігу» — факт про наше джерело,
 * а не про авто людини. Тестів під ним теж немає — мертвий експорт із тестом
 * під ним гірший за відсутній.
 */
describe("заголовки й підписи підказок", () => {
  test("видимий заголовок короткий і не порожній", () => {
    assert.ok(FRESHNESS_HEADING.length > 0);
    assert.ok(FRESHNESS_HEADING.length <= 40, `«${FRESHNESS_HEADING}» — це вже не заголовок`);
  });

  /**
   * 🔴 Значок «ⓘ» без підпису озвучується як «кнопка». Спільне «Докладніше» теж
   * не годиться: у списку елементів сторінки з нього не вибрати потрібний.
   */
  test("підпис підказки пояснює, що буде всередині", () => {
    assert.ok(FRESHNESS_HINT_LABEL.length > 0);
    assert.doesNotMatch(FRESHNESS_HINT_LABEL, /^(Докладніше|Детальніше|Інфо|Підказка)\.?$/i);
  });
});
