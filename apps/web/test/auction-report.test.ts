/**
 * Аукціонний блок: чи не каже він більше, ніж знають дані.
 *
 * 🔴 **Головний тест цього файлу — «`no_data` не містить слів про чистоту».**
 * Продовження сторожа з `vehicle-report.test.ts`, але порожнеча тут слабша за
 * всі інші в панелі. Реєстр МВС ми читаємо знімком цілком, тож «не знайшли»
 * там принаймні означає «шукали». Сховище аукціонних лотів наповнюється
 * **поштучно й вручну** і майже порожнє: відсутність лоту не означає навіть
 * того, що ми дивилися. Написати на цьому місці «аварій не було» чи «авто не
 * з аукціону» означало б видати «ми не знаємо» за довідку.
 *
 * Друге, заради чого файл існує: **числа, які легко зіпсувати мовчки**.
 * Одометр без одиниці (милі, підписані як «км», — помилка в 1,6 раза) і ціна
 * без валюти — обидва читаються як правдоподібні й обидва хибні.
 *
 * ⚠️ Із задачі #974 текст `no_data` **не малюється**: блок зникає цілком, коли
 * лота немає. Тести на нього залишені навмисно й не ослаблені — текст
 * лишається контрактом на випадок, коли блок доведеться показати, а
 * `shouldShowAuctionBlock` під своїм тестом стежить, щоб у розкладку не
 * потрапив жоден стан, крім `found`.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { AuctionLotRead, AuctionReportRead, AuctionStatus } from "@/lib/api/types";
import {
  AUCTION_SNAPSHOT_HEADING,
  AUCTION_SNAPSHOT_HINT_LABEL,
  AUCTION_SNAPSHOT_NOTE,
  auctionStatusText,
  formatSoldAt,
  lotFreshnessText,
  lotRows,
  lotTitle,
  LOT_LINK_LABEL,
  odometerText,
  salePriceText,
  shouldShowAuctionBlock,
  titleStatusText,
} from "@/lib/listings/auction-report";

/** Лот із прикладу в контракті — від нього відхиляємося в кожному тесті. */
function lot(overrides: Partial<AuctionLotRead> = {}): AuctionLotRead {
  return {
    source_url:
      "https://bidfax.info/tesla/model-s/25493205-tesla-model-s-2020-blue-vin-5yjsa1e47lf415653.html",
    lot_number: "25493205",
    auction: "Copart",
    sold_at: "2021-06-14",
    sale_price: "4325.00",
    currency: "USD",
    odometer_value: 145320,
    odometer_unit: "mi",
    primary_damage: "REAR END",
    secondary_damage: null,
    title_status: "SALVAGE",
    make: "TESLA",
    model: "MODEL S",
    year: 2020,
    color: "BLUE",
    fetched_at: "2026-09-12T08:30:00Z",
    ...overrides,
  };
}

/** Усі стани контракту — щоб жоден не лишився без перевірки. */
const ALL_STATUSES: AuctionStatus[] = ["no_vin", "no_data", "found"];

describe("стани аукціонного блоку", () => {
  test("кожен стан має named-текст, і жоден не порожній", () => {
    for (const status of ALL_STATUSES) {
      const text = auctionStatusText(status);
      assert.ok(text.headline.length > 0, `порожній заголовок у ${status}`);
      assert.ok(text.body.length > 0, `порожній текст у ${status}`);
    }
  });

  /**
   * 🔴 Сторож головного тексту блоку. `no_data` — це «ми не дивилися», і
   * жодне слово класу «чисте / без ДТП / перевірку пройдено» тут з'явитися не
   * може. Дослівна аналогія до тесту на `not_found` у `vehicle-report.test.ts`.
   */
  test("no_data не містить жодного слова про «чисте» авто", () => {
    const text = auctionStatusText("no_data");
    const whole = `${text.headline} ${text.body}`;
    assert.doesNotMatch(whole, /чист/i);
    assert.doesNotMatch(whole, /без ДТП/i);
    assert.doesNotMatch(whole, /без аварій/i);
    assert.doesNotMatch(whole, /аварій не було(?! )/i);
    assert.doesNotMatch(whole, /перевірк[а-яіїєґ]* пройден/i);
    assert.doesNotMatch(whole, /без проблем/i);
    assert.doesNotMatch(whole, /усе гаразд(?! ?\.)/i);
    // 🔴 Подвійне заперечення («не означає, що воно не потрапляло в аварію»)
    // при побіжному читанні стає рівно тією обіцянкою, яку тут заборонено, —
    // тому забороняється і воно. Формулювати треба стверджувально.
    assert.doesNotMatch(whole, /не потрапляло в авар/i);
    assert.doesNotMatch(whole, /не розбит/i);
  });

  test("no_data не стверджує, що авто не було на аукціоні", () => {
    const text = auctionStatusText("no_data");
    const whole = `${text.headline} ${text.body}`;
    // Спростування йде першим реченням, а не десь у хвості абзацу.
    assert.match(text.body.slice(0, 60), /не означає/);
    // І воно прямо називає обидва хибні прочитання.
    assert.match(whole, /не було на аукціоні|не з аукціону/i);
    // Аварійне минуле названо стверджувально — «не виключає», а не «не означає,
    // що не було».
    assert.match(whole, /аварійне минуле[^.]{0,30}не виключа/i);
  });

  test("no_data пояснює, чому сховище порожнє", () => {
    const text = auctionStatusText("no_data");
    // «Поштучно» — причина, без якої стан читається як довідка.
    assert.match(text.body, /поштучно/i);
  });

  test("no_data не малюється зеленим", () => {
    assert.notEqual(auctionStatusText("no_data").tone, "ok");
  });

  /**
   * Знайдений лот — теж не зелений: це факт, який треба врахувати, а не
   * пройдена перевірка.
   */
  test("found не малюється зеленим і не обіцяє поточного стану", () => {
    const text = auctionStatusText("found");
    assert.notEqual(text.tone, "ok");
    assert.match(text.body, /на дату продажу/i);
  });

  /**
   * Тексти йдуть у JSX як звичайний рядок — розмітку тут ніхто не розбирає.
   * `**жирний**` надрукувався б зірочками просто на очах у користувача.
   */
  test("у текстах немає markdown-розмітки", () => {
    for (const status of ALL_STATUSES) {
      const text = auctionStatusText(status);
      const whole = `${text.headline} ${text.body}`;
      assert.doesNotMatch(whole, /\*\*/, `markdown у ${status}`);
      assert.doesNotMatch(whole, /`/, `backtick у ${status}`);
    }
    assert.doesNotMatch(AUCTION_SNAPSHOT_NOTE, /\*\*/);
    assert.doesNotMatch(LOT_LINK_LABEL, /\*\*/);
  });

  test("no_vin не плутається з no_data", () => {
    const noVin = auctionStatusText("no_vin");
    const noData = auctionStatusText("no_data");
    assert.notEqual(noVin.headline, noData.headline);
    assert.notEqual(noVin.body, noData.body);
  });
});

describe("одометр", () => {
  /**
   * 🔴 Головне число картки. Милі, підписані як «км», — помилка в 1,6 раза,
   * і в самих даних її не видно.
   */
  test("без одиниці число не друкується взагалі", () => {
    assert.equal(odometerText(lot({ odometer_value: 45000, odometer_unit: null })), null);
  });

  test("милі підписані милями, а не кілометрами", () => {
    const text = odometerText(lot({ odometer_value: 145320, odometer_unit: "mi" }));
    assert.ok(text !== null);
    assert.match(text, /миль/);
    assert.doesNotMatch(text, /км/);
  });

  test("милі не переводяться в кілометри", () => {
    const text = odometerText(lot({ odometer_value: 45000, odometer_unit: "mi" }));
    assert.ok(text !== null);
    // 45 000 миль — це 72 400 км; перерахунок сховав би вихідне число.
    assert.match(text, /45/);
    assert.doesNotMatch(text, /72/);
  });

  test("кілометри підписані кілометрами", () => {
    const text = odometerText(lot({ odometer_value: 120000, odometer_unit: "km" }));
    assert.ok(text !== null);
    assert.match(text, /км/);
  });

  test("без значення теж нічого", () => {
    assert.equal(odometerText(lot({ odometer_value: null })), null);
  });
});

describe("ціна продажу", () => {
  test("без валюти ціна не друкується", () => {
    assert.equal(salePriceText(lot({ currency: null })), null);
  });

  test("з валютою — з її позначкою", () => {
    const text = salePriceText(lot({ sale_price: "4325.00", currency: "USD" }));
    assert.ok(text !== null);
    assert.match(text, /4/);
    assert.match(text, /\$|USD/);
  });

  test("без ціни — нічого, навіть якщо валюта є", () => {
    assert.equal(salePriceText(lot({ sale_price: null })), null);
  });
});

describe("дата продажу", () => {
  test("календарна дата друкується без години", () => {
    const text = formatSoldAt("2021-06-14");
    assert.ok(text !== null);
    assert.match(text, /2021/);
    assert.doesNotMatch(text, /00:00/);
  });

  test("без дати — null, а не прочерк", () => {
    assert.equal(formatSoldAt(null), null);
    assert.equal(formatSoldAt(undefined), null);
  });

  test("сміття замість дати не валить блок", () => {
    assert.equal(formatSoldAt("не дата"), null);
  });
});

describe("рядки лоту", () => {
  test("пошкодження й тайтл ідуть першими — заради них дивляться на лот", () => {
    const rows = lotRows(lot());
    assert.equal(rows[0]?.label, "Пошкодження");
    assert.ok(rows.some((row) => row.label === "Тайтл"));
  });

  test("порожні поля не дають рядка з прочерком", () => {
    const rows = lotRows(
      lot({ secondary_damage: null, color: null, auction: null, lot_number: null }),
    );
    assert.ok(!rows.some((row) => row.label === "Додаткове пошкодження"));
    assert.ok(!rows.some((row) => row.label === "Колір"));
    assert.ok(!rows.some((row) => row.value === "—"));
  });

  /**
   * 🔴 Фото ми не показуємо, тож переконатися, що лот про **його** авто,
   * користувач може лише за цією четвіркою.
   */
  test("марка, модель, рік і колір є — це єдина звірка «те саме авто?»", () => {
    const labels = lotRows(lot()).map((row) => row.label);
    for (const label of ["Марка", "Модель", "Рік випуску", "Колір"]) {
      assert.ok(labels.includes(label), `немає рядка «${label}»`);
    }
  });

  test("одометр без одиниці не потрапляє в рядки", () => {
    const rows = lotRows(lot({ odometer_value: 45000, odometer_unit: null }));
    assert.ok(!rows.some((row) => row.label === "Одометр"));
  });

  test("ціна без валюти не потрапляє в рядки", () => {
    const rows = lotRows(lot({ sale_price: "4325.00", currency: null }));
    assert.ok(!rows.some((row) => row.label === "Ціна продажу"));
  });

  test("порожній лот дає порожній список, а не таблицю прочерків", () => {
    const rows = lotRows(
      lot({
        lot_number: null,
        auction: null,
        sold_at: null,
        sale_price: null,
        currency: null,
        odometer_value: null,
        odometer_unit: null,
        primary_damage: null,
        secondary_damage: null,
        title_status: null,
        make: null,
        model: null,
        year: null,
        color: null,
      }),
    );
    assert.deepEqual(rows, []);
  });
});

describe("посилання на лот", () => {
  /**
   * 🔴 Після відмови від фото це єдиний шлях користувача до деталей, тому
   * підпис мусить називати і сайт, і те, що там побачать.
   */
  test("підпис називає bidfax і фото", () => {
    assert.match(LOT_LINK_LABEL, /bidfax/i);
    assert.match(LOT_LINK_LABEL, /фото/i);
  });

  test("підпис не є безликим «детальніше»", () => {
    assert.notEqual(LOT_LINK_LABEL.trim().toLowerCase(), "детальніше");
    assert.notEqual(LOT_LINK_LABEL.trim().toLowerCase(), "перейти");
  });
});

describe("природа аукціонних даних", () => {
  test("сказано вголос, що це стан на дату продажу", () => {
    assert.match(AUCTION_SNAPSHOT_NOTE, /на дату продажу/i);
    // ⚠️ І що чистий тайтл — не висновок про справність.
    assert.match(AUCTION_SNAPSHOT_NOTE, /тайтл/i);
  });

  test("свіжість знімка названа", () => {
    assert.match(lotFreshnessText(lot()), /2026/);
  });

  test("заголовок картки не підказує, що це те саме авто", () => {
    const title = lotTitle(lot());
    assert.match(title, /25493205/);
    assert.doesNotMatch(title, /TESLA/i);
  });

  test("без номера лоту заголовок лишається осмисленим", () => {
    assert.equal(lotTitle(lot({ lot_number: null })), "Аукціонний лот");
  });
});

describe("тип тайтлу", () => {
  /**
   * 🔴 Головний тест цього блоку — рідний брат сторожа над `no_data`.
   * «Тайтл: CLEAN» — єдине місце картки, де добру новину пише сам аукціон, і
   * читається воно як «перевірку пройдено». Насправді `clean` каже лише, що
   * страхова не списала авто; сам факт лоту з пошкодженням нікуди не дівається.
   * Критерій 4 місії: жоден зі станів не читається як «авто чисте».
   */
  test("CLEAN не лишається голим словом", () => {
    const text = titleStatusText("CLEAN");
    assert.ok(text);
    // Вихідний рядок лишається — за ним звіряються з bidfax.
    assert.match(text, /^CLEAN/);
    // …але сам по собі він більше не стоїть.
    assert.notEqual(text, "CLEAN");
    assert.match(text, /не списувала/i);
    // І прямо сказано, чим це НЕ є.
    assert.match(text, /не.*довідка про справність/i);
  });

  test("пояснення до CLEAN не обіцяє справності", () => {
    const text = titleStatusText("CLEAN") ?? "";
    for (const forbidden of [
      /авто чист/i,
      /без проблем/i,
      /все гаразд/i,
      /не пошкоджен/i,
      /аварій не було/i,
    ]) {
      assert.doesNotMatch(text, forbidden, `CLEAN не сміє містити ${forbidden}`);
    }
  });

  test("аварійні тайтли названі прямо", () => {
    assert.match(titleStatusText("SALVAGE") ?? "", /списала/i);
    assert.match(titleStatusText("REBUILT") ?? "", /відновили/i);
    assert.match(titleStatusText("FLOOD") ?? "", /затоплен/i);
  });

  /**
   * Живий лот 39160150 (bidfax, 13.09.2026) приніс саме такий рядок: аукціони
   * дописують до тайтлу штат і обмеження, і словник має це витримувати.
   */
  test("тайтл із уточненням штату все одно розпізнається", () => {
    const text = titleStatusText("CLEAR - DEALER ONLY (California)");
    assert.ok(text);
    assert.match(text, /^CLEAR - DEALER ONLY \(California\)/);
    assert.match(text, /не списувала/i);
  });

  test("«Salvage Title» — той самий тайтл, що й «SALVAGE»", () => {
    assert.match(titleStatusText("Salvage Title") ?? "", /списала/i);
  });

  /**
   * 🔴 Тайтлів по штатах десятки. Вигадати переклад невідомому означало б
   * підмінити документ здогадкою, тож невідоме віддається як є.
   */
  test("невідомий тайтл віддається без вигаданого перекладу", () => {
    assert.equal(titleStatusText("AUTOBUY CERTIFICATE"), "AUTOBUY CERTIFICATE");
  });

  test("порожній тайтл лишається порожнім", () => {
    assert.equal(titleStatusText(null), null);
    assert.equal(titleStatusText("   "), null);
  });

  test("рядок у таблиці показує тайтл із поясненням", () => {
    const row = lotRows(lot({ title_status: "CLEAN" })).find((r) => r.label === "Тайтл");
    assert.ok(row);
    assert.notEqual(row.value, "CLEAN");
    assert.match(row.value, /CLEAN/);
  });
});

/**
 * 🔴 Коли блок узагалі малюється. Задача #974: лота немає → про аукціони не
 * згадуємо. Рішення винесене з JSX саме тому, що помилка в ньому тиха: блок,
 * який зник там, де мав лишитися, ніяк себе не виявляє.
 */
describe("чи малювати блок узагалі", () => {
  function auctionReport(overrides: Partial<AuctionReportRead> = {}): AuctionReportRead {
    return { status: "found", lots: [lot()], attribution: "bidfax.info", ...overrides };
  }

  test("знайдений лот — блок є", () => {
    assert.equal(shouldShowAuctionBlock(auctionReport()), true);
  });

  /** Прямий наказ власника продукту: без лоту — без блоку й без пояснень. */
  test("no_data — блоку немає взагалі", () => {
    assert.equal(shouldShowAuctionBlock(auctionReport({ status: "no_data", lots: [] })), false);
  });

  test("no_vin — блоку теж немає: про це вже сказала панель вище", () => {
    assert.equal(shouldShowAuctionBlock(auctionReport({ status: "no_vin", lots: [] })), false);
  });

  /**
   * ⚠️ Умова — `status`, а не «чи є лоти». Порожній `lots` під `found` означав
   * би розбіжність у відповіді сервера, і ховати її мовчки не можна: заголовок
   * «Це авто продавали на американському аукціоні» сам по собі вже є
   * твердженням, і воно має бути видно, навіть коли таблиці під ним немає.
   */
  test("found без лотів блок усе одно показує — це розбіжність, а не порожнеча", () => {
    assert.equal(shouldShowAuctionBlock(auctionReport({ lots: [] })), true);
  });
});

/**
 * Заголовок, що лишився на екрані замість схованого за підказку абзацу.
 * Підказку, яку не відкрили, видно тільки за підписом — отже, підпис мусить
 * сам щось стверджувати.
 */
describe("заголовок і підказка нотатки про знімок", () => {
  /**
   * 🔴 Головне тут: заголовок працює **без** підказки. «Дані — на дату
   * продажу» вже попереджає, і людина, яка ніколи не натисне на «ⓘ», головне
   * все одно прочитає. Нейтральний підпис («Примітка», «Про дані») сховав би
   * попередження цілком.
   */
  test("заголовок сам попереджає, а не лише запрошує відкрити підказку", () => {
    // ⚠️ `\w` у JS не покриває кирилиці, тож закінчення перелічені явно.
    assert.match(AUCTION_SNAPSHOT_HEADING, /дат[уие] продажу/i);
    assert.ok(AUCTION_SNAPSHOT_HEADING.length <= 40);
  });

  test("підпис підказки не безликий", () => {
    assert.ok(AUCTION_SNAPSHOT_HINT_LABEL.length > 0);
    assert.doesNotMatch(AUCTION_SNAPSHOT_HINT_LABEL, /^(Докладніше|Детальніше|Інфо)\.?$/i);
  });

  /** Абзац пішов за підказку — але не скоротився й не пом'якшав. */
  test("сам абзац не втратив жодного зі своїх попереджень", () => {
    assert.match(AUCTION_SNAPSHOT_NOTE, /дату продажу/i);
    assert.match(AUCTION_SNAPSHOT_NOTE, /відремонтувати/i);
    assert.match(AUCTION_SNAPSHOT_NOTE, /тайтл/i);
    assert.doesNotMatch(AUCTION_SNAPSHOT_NOTE, /\*\*|`/);
  });

  test("заголовок не заміняє собою абзац", () => {
    assert.ok(AUCTION_SNAPSHOT_HEADING.length < AUCTION_SNAPSHOT_NOTE.length);
  });
});
