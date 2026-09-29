/**
 * Ряд пробігу: чи не каже блок більше, ніж ми справді спостерігали.
 *
 * 🔴 **Головний тест цього файлу — «одна точка не читається як „не
 * змінювався“».** До міграції `b8e2d4a71f39` зліпок пробігу не тримав, тож
 * одразу після релізу ряд із однієї точки буде станом **усіх** наявних
 * оголошень. Сказати на цьому місці «пробіг не змінювався» — це збрехати
 * мовчанням: ми не спостерігали жодної зміни, що зовсім не те саме, що
 * «змін не було». Тест нижче — сторож проти наступного, хто «спростить»
 * формулювання.
 *
 * 🔴 **Другий сторож — `null` проти `0`.** Пробіг, якого в оголошенні немає
 * (не-авто, нове авто з формою «без пробігу»), приходить як `null`.
 * Перетворити його на нуль — значить намалювати падіння 258 → 0 там, де
 * продавець просто не заповнив поле, тобто звинуватити людину в скрученому
 * одометрі на підставі відсутніх даних. Нуль при цьому — **законне**
 * значення, і викинути його з ряду теж не можна: обидві помилки перевіряються
 * окремо.
 *
 * ⚠️ Третій — падіння називається фактом, а не вироком. Заради цього випадку
 * фіча й існує, тому спокуса написати «скручено» найбільша саме тут; але
 * продавець міг і виправити друкарську помилку. Та сама засада, що в
 * `vehicle-report.test.ts`: показуємо, що сталося, висновок лишаємо людині.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  buildMileageSeries,
  formatMileage,
  mileageChangeText,
  mileageChangeTone,
  mileageDirection,
  mileageSeriesText,
  shouldRenderMileage,
} from "@/lib/listings/mileage";

/** Дати в тестах форматуємо тривіально — перевіряємо текст, а не локаль. */
const isoDate = (iso: string) => iso.slice(0, 10);

const version = (captured_at: string, mileage_thou: number | null) => ({
  captured_at,
  mileage_thou,
});

describe("buildMileageSeries", () => {
  test("порожній вхід дає порожній ряд, і блок не показується", () => {
    const series = buildMileageSeries([]);
    assert.deepEqual(series.points, []);
    assert.equal(series.latest, null);
    assert.equal(series.earliest, null);
    assert.equal(series.hasDrop, false);
    assert.equal(shouldRenderMileage(series), false);
  });

  test("версії без пробігу не стають нулями — вони зникають із ряду", () => {
    // Саме тут `?? 0` перетворив би квартиру на авто з нульовим пробігом.
    const series = buildMileageSeries([
      version("2026-09-01T10:00:00Z", null),
      version("2026-09-02T10:00:00Z", null),
    ]);
    assert.deepEqual(series.points, []);
    assert.equal(shouldRenderMileage(series), false);
    assert.equal(series.hasDrop, false);
  });

  test("нуль — законне значення пробігу й з ряду не зникає", () => {
    // Дзеркало попереднього тесту: перевірка «на правдивість» замість
    // перевірки типу мовчки викинула б нове авто з нульовим пробігом.
    const series = buildMileageSeries([version("2026-09-01T10:00:00Z", 0)]);
    assert.equal(series.points.length, 1);
    assert.equal(series.points[0]?.thou, 0);
    assert.equal(shouldRenderMileage(series), true);
  });

  test("ряд упорядковується від найстарішої точки до найсвіжішої", () => {
    // Сторінка історії віддає події найсвіжішими вперед — ряд читається навпаки.
    const series = buildMileageSeries([
      version("2026-09-10T10:00:00Z", 261),
      version("2026-09-01T10:00:00Z", 258),
    ]);
    assert.deepEqual(
      series.points.map((point) => point.thou),
      [258, 261],
    );
    assert.equal(series.earliest?.thou, 258);
    assert.equal(series.latest?.thou, 261);
  });

  test("повтор того самого значення не множить точки", () => {
    // Зліпок пишеться й на зміну ціни, тож те саме число повторюється часто.
    const series = buildMileageSeries([
      version("2026-09-01T10:00:00Z", 258),
      version("2026-09-02T10:00:00Z", 258),
      version("2026-09-03T10:00:00Z", 261),
    ]);
    assert.deepEqual(
      series.points.map((point) => point.thou),
      [258, 261],
    );
    // Датою зміни лишається перша поява значення, а не остання.
    assert.equal(series.earliest?.capturedAt, "2026-09-01T10:00:00Z");
  });

  test("прогалина між значеннями не робить падіння з нічого", () => {
    const series = buildMileageSeries([
      version("2026-09-01T10:00:00Z", 258),
      version("2026-09-02T10:00:00Z", null),
      version("2026-09-03T10:00:00Z", 261),
    ]);
    assert.deepEqual(
      series.points.map((point) => point.thou),
      [258, 261],
    );
    assert.equal(series.hasDrop, false);
  });

  test("падіння помічається навіть тоді, коли потім пробіг знову виріс", () => {
    // Скрутили, а потім виправили вгору — остання пара показує зростання,
    // і ряд, який дивиться лише на неї, промовчав би про головне.
    const series = buildMileageSeries([
      version("2026-09-01T10:00:00Z", 258),
      version("2026-09-02T10:00:00Z", 216),
      version("2026-09-03T10:00:00Z", 262),
    ]);
    assert.equal(series.hasDrop, true);
  });
});

describe("mileageSeriesText", () => {
  test("одна точка: «відстежуємо з …», а не «не змінювався»", () => {
    // 🔴 Головний тест файлу — див. докстрінг.
    const series = buildMileageSeries([version("2026-09-29T10:00:00Z", 258)]);
    const text = mileageSeriesText(series, isoDate);

    assert.ok(text);
    assert.match(text, /258 тис\. км/);
    assert.match(text, /Відстежуємо з 2026-09-29/);
    // Жодного твердження про відсутність змін: ми їх не спостерігали, а не
    // встановили, що їх не було.
    assert.doesNotMatch(text, /не змін/i);
    assert.doesNotMatch(text, /без змін/i);
  });

  test("дві точки: названі і поточне значення, і з чого почали", () => {
    const series = buildMileageSeries([
      version("2026-09-01T10:00:00Z", 258),
      version("2026-09-10T10:00:00Z", 261),
    ]);
    const text = mileageSeriesText(series, isoDate);

    assert.ok(text);
    assert.match(text, /261 тис\. км/);
    assert.match(text, /258 тис\. км/);
    assert.match(text, /1 зміна/);
  });

  test("порожній ряд не дає рядка взагалі", () => {
    assert.equal(mileageSeriesText(buildMileageSeries([]), isoDate), null);
  });
});

describe("mileageChangeText", () => {
  test("падіння показується фактом, без звинувачень", () => {
    const text = mileageChangeText(258, 216);

    assert.match(text, /Було 258 тис\. км/);
    assert.match(text, /стало 216 тис\. км/);
    assert.match(text, /42 тис\. км менше/);
    // Висновок лишається людині: продавець міг і виправити друкарську помилку.
    assert.doesNotMatch(text, /скручен/i);
    assert.doesNotMatch(text, /шахра/i);
    assert.doesNotMatch(text, /обман/i);
    assert.doesNotMatch(text, /підроб/i);
  });

  test("зростання — це просто зростання", () => {
    assert.match(mileageChangeText(258, 261), /3 тис\. км більше/);
  });

  test("підсвічується лише падіння", () => {
    assert.equal(mileageChangeTone(258, 216), "warning");
    assert.equal(mileageChangeTone(258, 261), "neutral");
    assert.equal(mileageChangeTone(258, 258), "neutral");
  });
});

describe("mileageDirection", () => {
  test("рівність — це «same», а не «up»", () => {
    // Межа рівності: саме на ній розходяться три незалежні `>`.
    assert.equal(mileageDirection(258, 258), "same");
    assert.equal(mileageDirection(258, 259), "up");
    assert.equal(mileageDirection(258, 257), "down");
  });
});

describe("formatMileage", () => {
  test("одиниця — тисячі кілометрів, і вона названа", () => {
    // ⚠️ Помилка на тисячу разів: без одиниці «258» прочиталося б як 258 км.
    assert.match(formatMileage(258), /^258\s+тис\. км$/u);
  });

  test("нуль друкується нулем, а не порожнечею", () => {
    assert.match(formatMileage(0), /^0\s+тис\. км$/u);
  });
});
