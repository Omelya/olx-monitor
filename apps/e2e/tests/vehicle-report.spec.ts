import {
  clearStolenSnapshotMark,
  markStolenSnapshotImported,
  seedStolenVehicle,
  seedVehicleListing,
  seedVehicleRegistrations,
  uniqueVin,
} from "../src/db";
import { expect, test } from "../src/fixtures";

/**
 * Панель «Дані про авто» на сторінці історії оголошення — у справжньому
 * браузері, на справжньому ланцюзі «Next → API → Postgres».
 *
 * ## Чому тут перевіряються **названі стани**, а не щасливий шлях
 *
 * Щасливий шлях (`found` із записами в реєстрі) — тут найрідкісніший: хоч один
 * запис має приблизно кожне п'яте оголошення про авто. Головний стан —
 * `no_vin`, і це 73 % оголошень. Тому порядок тестів тут зворотний до
 * звичного: спершу порожні стани, потім знахідка.
 *
 * 🔴 **Предмет перевірки — не «блок відмальовано», а що саме він каже.**
 * Панель робить твердження про чуже авто, і єдина справді небезпечна поломка —
 * не порожній екран, а текст, який читається як «з авто все гаразд» там, де
 * ми нічого не перевіряли. Тому в кожному порожньому стані стоїть сторож на
 * слова класу «чисте / без проблем / перевірку пройдено».
 *
 * ## Дані сіються в базу, а не качаються з data.gov.ua
 *
 * Набір МВС — 580 МБ і години імпорту; e2e не має до нього ходити. Рядки
 * `vehicle_registrations` / `stolen_vehicles` кладуться напряму
 * (`src/db.ts`), довідник кодів операцій наповнює міграція.
 */

/** Блок панелі. `data-testid` тут навмисно: стани читаються з атрибутів. */
const PANEL = "[data-testid='vehicle-report']";

/**
 * Слова, яких у порожніх станах бути не може.
 *
 * 🔴 Це і є критерій, заради якого писалися ці тести: `no_vin` і `not_found`
 * означають «ми нічого не перевірили», а не «перевірили й усе гаразд».
 * Регулярка — на корені, бо відмінювання тут різне («чисте», «чистий»).
 *
 * ⚠️ **«гаразд» сюди не входить, і це не недогляд.** Текст `not_found`
 * навмисно починається словами «Це не означає, що з авто все гаразд» — тобто
 * містить цю фразу саме тому, що заперечує її. Сторож на голий підрядок
 * ловив би найчеснішу фразу панелі як порушення; перевірку на те, що
 * заперечення на місці, робить окреме твердження в самому тесті.
 */
const FALSE_ASSURANCE = /чист(е|ий|а)|без проблем|перевірку пройдено|юридично прозор/i;

/** Перейти в картку історії оголошення й дочекатися панелі. */
async function openReport(page: import("@playwright/test").Page, listingId: number) {
  await page.goto(`/history/${listingId}`, { waitUntil: "networkidle" });
  const panel = page.locator(PANEL);
  await expect(panel).toBeVisible();
  return panel;
}

test.describe("Панель «Дані про авто»", () => {
  test("🔴 без VIN блок лишається на місці й каже, що VIN не вказано", async ({
    signedIn: page,
    account,
  }) => {
    // Головний сценарій, а не крайовий: VIN є приблизно в чверті оголошень.
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Skoda Octavia 1.6 TDI",
      price: 8500,
      currency: "USD",
      params: { brand: "Skoda", model: "Octavia", year: 2012, fuel: "Дизель" },
    });

    const panel = await openReport(page, listingId);

    // 🔴 Головне твердження: блок **не зникає**. Мовчазне зникнення читалося б
    // як «з авто все гаразд» — найгірша з можливих неправд у цій панелі.
    await expect(panel).toHaveAttribute("data-status", "no_vin");
    await expect(panel.getByText("Продавець не вказав VIN")).toBeVisible();
    await expect(
      panel.getByText(/Без VIN звірити оголошення з реєстром МВС нема за чим/),
    ).toBeVisible();

    // І це не помилка: жодного слова про збій, і кнопки «спробувати ще» теж.
    await expect(panel.getByText(/не вдалося завантажити|помилка|спробувати ще/i)).toHaveCount(0);
    // І не обіцянка: «чисте» тут не пишуть.
    await expect(panel.getByText(FALSE_ASSURANCE)).toHaveCount(0);

    // Ланцюжка дій і звірки атрибутів у цьому стані немає — звіряти нема з чим.
    await expect(panel.getByRole("heading", { name: "Реєстраційні дії з 2021 року" })).toHaveCount(
      0,
    );
    await expect(panel.getByRole("heading", { name: "Оголошення проти реєстру" })).toHaveCount(0);
  });

  test("valid VIN, порожній реєстр — це не «авто чисте»", async ({ signedIn: page, account }) => {
    const vin = uniqueVin("NF");
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Volkswagen Passat B8",
      params: { vin, brand: "Volkswagen", model: "Passat", year: 2015 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel).toHaveAttribute("data-status", "not_found");
    await expect(panel.getByText("У реєстрі МВС цього VIN немає")).toBeVisible();
    // 🔴 Текст мусить починатися з того, чим цей стан **не** є.
    await expect(panel.getByText(/Це не означає, що з авто все гаразд/)).toBeVisible();
    // …і пояснювати причину: набір веде дії лише з 2021 року.
    await expect(panel.getByText(/веде реєстраційні дії\s+з 2021 року/)).toBeVisible();

    // VIN показано — людина має бачити, за чим саме шукали.
    await expect(panel.getByText(`VIN ${vin}`)).toBeVisible();
  });

  test("знайдено: дії за датою, технічні не рахуються за зміну власника", async ({
    signedIn: page,
    account,
  }) => {
    const vin = uniqueVin("FD");
    // Реальний ланцюжок: зміна власника + два технічні коди. Очікуваний
    // лічильник — 1, а не 3: саме на цьому найлегше збрехати покупцеві.
    await seedVehicleRegistrations([
      // Навмисно не за датою: у файлі МВС чверть історій лежить розсипом, і
      // сортує їх бекенд. Тест перевіряє результат, а не порядок вставки.
      {
        vin,
        registeredOn: "2024-08-19",
        operCode: 440,
        brand: "TOYOTA",
        model: "CAMRY",
        makeYear: 2017,
      },
      {
        vin,
        registeredOn: "2022-04-11",
        operCode: 315,
        brand: "TOYOTA",
        model: "CAMRY",
        makeYear: 2017,
        color: "ЧОРНИЙ",
        body: "СЕДАН",
        // 🔴 Два словники про одне пальне: реєстр пише «ДИЗЕЛЬНЕ ПАЛИВО»,
        // OLX у тій самій графі має «Дизель». Це не розбіжність, і рядок
        // нижче (`toHaveCount(1)`) стежить саме за тим, щоб вона не
        // з'являлася поряд зі справжньою — по році випуску.
        fuel: "ДИЗЕЛЬНЕ ПАЛИВО",
        // Рівно 2500 см³ — те саме, що 2.5 л в оголошенні. Реальні 2494
        // дали б **другу** розбіжність (округлення в документах), і тест про
        // рік випуску перевіряв би заразом ще й її.
        capacityCm3: 2500,
      },
      {
        vin,
        registeredOn: "2023-02-02",
        operCode: 254,
        brand: "TOYOTA",
        model: "CAMRY",
        makeYear: 2017,
      },
    ]);
    // Рік в оголошенні навмисно інший (2019 проти 2017) — це і є та сама
    // розбіжність, заради якої панель узагалі малює два стовпці поруч.
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Toyota Camry 2.5",
      price: 21000,
      currency: "USD",
      params: {
        vin,
        brand: "Toyota",
        model: "Camry",
        year: 2019,
        color: "чорний",
        fuel: "Дизель",
        engineLitres: 2.5,
      },
    });

    const panel = await openReport(page, listingId);
    await expect(panel).toHaveAttribute("data-status", "found");

    // 🔴 Лічильник: одна дія зі зміною власника, попри три дії в ланцюжку.
    await expect(
      panel.getByText("У реєстрі з 2021 року — 1 дія зі зміною власника."),
    ).toBeVisible();

    // Усі три дії показані, і найстаріша — згори.
    const actions = panel.locator("ol > li");
    await expect(actions).toHaveCount(3);
    await expect(actions.nth(0)).toContainText("2022");
    await expect(actions.nth(1)).toContainText("2023");
    await expect(actions.nth(2)).toContainText("2024");
    // Мітка групи в технічної дії — не «зміна власника».
    await expect(actions.nth(0)).toContainText("зміна власника");
    await expect(actions.nth(2)).not.toContainText("зміна власника");

    // Звірка: розбіжність по року випуску названа й підсвічена.
    await expect(panel.getByRole("heading", { name: "Оголошення проти реєстру" })).toBeVisible();
    await expect(
      panel.getByText(/Знайдено 1 розбіжність між оголошенням і реєстром/),
    ).toBeVisible();
    const mismatched = panel.locator("[data-mismatch='true']");
    await expect(mismatched).toHaveCount(1);
    await expect(mismatched).toContainText("Рік випуску");
    await expect(mismatched).toContainText("2017");
    await expect(mismatched).toContainText("2019");

    // ⚠️ Критерій 6: панель каже, чого в ній немає, замість прочерків.
    await expect(
      panel.getByText(/Підтвердженого пробігу й повної історії ДТП тут немає/),
    ).toBeVisible();
    // Атрибуція CC BY — дослівно з відповіді, вимога ліцензії.
    await expect(panel.getByText(/data\.gov\.ua \(CC BY 4\.0\)/)).toBeVisible();
  });

  test("🔴 авто в розшуку видно без гортання", async ({ signedIn: page, account }) => {
    const vin = uniqueVin("WT");
    await markStolenSnapshotImported();
    await seedVehicleRegistrations([
      { vin, registeredOn: "2023-06-01", operCode: 315, brand: "BMW", model: "X5", makeYear: 2018 },
    ]);
    await seedStolenVehicle({
      vin,
      brand: "BMW",
      model: "X5",
      color: "ЧОРНИЙ",
      seizedOn: "2025-03-14",
      organUnit: "ГУНП у м. Києві",
    });
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "BMW X5 xDrive30d",
      price: 38000,
      currency: "USD",
      params: { vin, brand: "BMW", model: "X5", year: 2018 },
    });

    const panel = await openReport(page, listingId);
    await expect(panel).toHaveAttribute("data-wanted", "wanted");

    const verdict = panel.getByText("Цей VIN є в реєстрі розшуку");
    await expect(verdict).toBeVisible();
    await expect(panel.getByText(/Купівля такого авто — це щонайменше вилучення/)).toBeVisible();

    // 🔴 «Видно без гортання» — твердження про екран, а не про DOM: вердикт
    // мусить бути в межах першого видимого екрана, без прокрутки сторінки.
    const box = await verdict.boundingBox();
    const viewport = page.viewportSize();
    expect(box, "вердикт розшуку не має boundingBox").not.toBeNull();
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
    expect(box!.y).toBeLessThan(viewport!.height);
  });

  test("вибракування (код 540) названо окремою врізкою", async ({ signedIn: page, account }) => {
    const vin = uniqueVin("SC");
    await seedVehicleRegistrations([
      {
        vin,
        registeredOn: "2021-09-03",
        operCode: 315,
        brand: "DAEWOO",
        model: "LANOS",
        makeYear: 2007,
      },
      {
        vin,
        registeredOn: "2024-01-22",
        operCode: 540,
        brand: "DAEWOO",
        model: "LANOS",
        makeYear: 2007,
      },
    ]);
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Daewoo Lanos",
      params: { vin, brand: "Daewoo", model: "Lanos", year: 2007 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel.getByText("Знято з обліку через вибракування")).toBeVisible();
    await expect(panel.getByText(/формально його вже не існує/)).toBeVisible();
  });
});

/**
 * Розшук без знімка — і з ним.
 *
 * 🔴 **Серійно, і це не перестраховка.** Мітка імпорту знімка розшуку —
 * `registry_imports`, де `dataset` є первинним ключем, тобто стан **спільний
 * на всю базу**. Тест, який перевіряє «знімка немає», і тест, який його
 * ставить, паралельно в одній базі перевіряли б не те, що написано в їхніх
 * назвах — і падали б через раз.
 *
 * ⚠️ Мітка лишається поставленою після цього блока навмисно: решта прогону
 * (і сусідні спеки) не має бачити базу в стані «знімка немає».
 */
test.describe("Вердикт розшуку залежить від наявності знімка", () => {
  test.describe.configure({ mode: "serial" });

  test("без знімка реєстру — «не знаємо», а не «не в розшуку»", async ({
    signedIn: page,
    account,
  }) => {
    await clearStolenSnapshotMark();
    const vin = uniqueVin("UK");
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Renault Megane",
      params: { vin, brand: "Renault", model: "Megane", year: 2016 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel).toHaveAttribute("data-wanted", "unknown");
    await expect(panel.getByText("Розшук перевірити не вдалося")).toBeVisible();
    // 🔴 Стан мусить сам себе відмежувати від «не в розшуку».
    await expect(panel.getByText(/Це не «не в розшуку»/)).toBeVisible();
    await expect(panel.getByText(FALSE_ASSURANCE)).toHaveCount(0);
  });

  test("зі знімком і без збігу — «не в розшуку», із застереженням про свіжість", async ({
    signedIn: page,
    account,
  }) => {
    await markStolenSnapshotImported();
    const vin = uniqueVin("NW");
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Renault Megane",
      params: { vin, brand: "Renault", model: "Megane", year: 2016 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel).toHaveAttribute("data-wanted", "not_wanted");
    await expect(panel.getByText("У реєстрі розшуку цього VIN немає")).toBeVisible();
    // Навіть у «зеленому» стані панель не обіцяє більше, ніж перевірила.
    await expect(panel.getByText(/Знімок не\s+оновлюється щохвилини/)).toBeVisible();
  });
});
