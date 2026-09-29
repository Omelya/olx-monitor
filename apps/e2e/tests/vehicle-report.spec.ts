import {
  clearStolenSnapshotMark,
  markStolenSnapshotImported,
  seedStolenVehicle,
  seedVehicleListing,
  seedVehicleRegistrations,
  uniqueVin,
} from "../src/db";
import { expect, signIn, test } from "../src/fixtures";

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
 * ## ⚠️ Із задачі #1055 у панелі три різні «не показано»
 *
 * 1. **Панелі немає взагалі** — оголошення не про авто (`not_a_vehicle`). Тут
 *    зникнення нікого не обманює: для квартири питання «що каже реєстр
 *    транспортних засобів» не стоїть.
 * 2. **Панель є, у ній один рядок** — авто є, реєстр не відповів (`no_vin`,
 *    `invalid_vin`, `not_found`). Тут зникнення прочиталося б як «перевірили,
 *    усе гаразд», тому рядок обов'язковий.
 * 3. **Вміст є, але складений** — `found`: `<details>` без `open`, людина
 *    розгортає сама.
 *
 * 🔴 **Практичний наслідок для всього, що нижче: у `found` майже кожне
 * твердження вимагає спершу `expandReport()`.** Без цього `toBeVisible()` на
 * вмісті `<details>` падає (браузер не рендерить складений вміст), а
 * `toHaveCount(0)` — навпаки, **зеленітиме на будь-якій поломці**: елемента
 * «немає» просто тому, що його не розгорнули. Другий випадок небезпечніший,
 * тому кожен `toHaveCount(0)` у `found` стоїть **після** розгортання.
 *
 * ⚠️ Виняток — пришпилені сигнали (розшук `wanted`, вибракування): вони
 * навмисно видимі й у складеному стані, і тести на них розгортання **не**
 * роблять — саме це в них і перевіряється.
 *
 * ## ⚠️ Порожній стан — це один рядок (задача #974)
 *
 * Раніше панель у порожньому стані малювала три врізки поспіль: стан звіту,
 * розшук і аукціони, кожна з власним абзацом про ту саму відсутність. Тепер
 * лишається **одне речення**, а блоки, яким нема чого сказати, зникають.
 * Засада не змінилася — порожнеча й далі мусить бути названою відповіддю, а
 * не дірою в розкладці, — змінився її обсяг.
 *
 * Прямий наслідок для цих тестів: **усе, що стосується розшуку, вимагає
 * записів у реєстрі**. Без них статус — `not_found`, панель згорнута, і
 * вердикту розшуку на екрані немає взагалі. Тести нижче сіють реєстрацію саме
 * тому, а не для повноти картини.
 *
 * ## Дані сіються в базу, а не качаються з data.gov.ua
 *
 * Набір МВС — 580 МБ і години імпорту; e2e не має до нього ходити. Рядки
 * `vehicle_registrations` / `stolen_vehicles` кладуться напряму
 * (`src/db.ts`), довідник кодів операцій наповнює міграція.
 */

/** Блок панелі. `data-testid` тут навмисно: стани читаються з атрибутів. */
const PANEL = "[data-testid='vehicle-report']";

/** Той самий один рядок, у який панель згортається в чотирьох станах із п'яти. */
const COLLAPSED = "[data-testid='vehicle-report-collapsed']";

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

/**
 * Розгорнути `<details>` із вмістом `found` (задача #1055).
 *
 * 🔴 Клік по `<summary>`, а не `details.evaluate(d => d.open = true)`: другий
 * спосіб перевірив би розкладку в стані, до якого в браузері немає дороги, і
 * зеленів би навіть тоді, коли `<summary>` перестав бути клікабельним. Ідемо
 * тим самим шляхом, що й людина.
 */
async function expandReport(panel: import("@playwright/test").Locator) {
  const details = panel.locator("[data-testid='vehicle-report-details']");
  await expect(details).toBeVisible();
  if (await details.evaluate((node: HTMLDetailsElement) => node.open)) {
    return details;
  }
  await details.locator("summary").click();
  await expect(details).toHaveAttribute("open", "");
  return details;
}

test.describe("Панель «Дані про авто»", () => {
  /**
   * 🔴 Головний тест задачі #1055 — і єдиний у файлі, що перевіряє **відсутність
   * усієї панелі**.
   *
   * Решта файлу стоїть на засаді «порожнеча мусить бути названою відповіддю»:
   * під авто-оголошенням зникнення панелі прочиталося б як «перевірили, з авто
   * все гаразд». Тут — інший клас. Оголошення про продаж квартири (категорія
   * 1758, поза гілкою «Легкові автомобілі»), і звірка з реєстром транспортних
   * засобів для неї не «не вдалася», а просто не стоїть: хибного полегшення з
   * її відсутності ніхто не виведе, бо полегшуватися нема від чого.
   *
   * ⚠️ Тест перевіряє **дві** речі, і друга не менш важлива за першу: панелі
   * немає, **але сторінка історії відкрилася**. Зникнення секції через
   * `shouldRenderPanel` і зникнення через п'ятисотку виглядають на скріншоті
   * однаково, а означають протилежне.
   */
  test("🔴 не-авто: панелі немає зовсім, а сторінка історії відкривається", async ({
    signedIn: page,
    account,
  }) => {
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "3-к квартира, Печерський район",
      price: 145000,
      currency: "USD",
      // Поза гілкою «Легкові автомобілі» (108) — саме це й дає `not_a_vehicle`.
      categoryId: 1758,
    });

    await page.goto(`/history/${listingId}`, { waitUntil: "networkidle" });

    /*
      Сторінка справді відкрилася — заголовок оголошення на місці.

      ⚠️ `level: 1` обов'язковий: та сама назва вдруге стоїть в `h3` картки
      сповіщення нижче на цій самій сторінці, і локатор без рівня падає на
      strict mode violation, а не на поломці.
    */
    await expect(
      page.getByRole("heading", { level: 1, name: "3-к квартира, Печерський район" }),
    ).toBeVisible();

    // …а панелі немає: ні секції, ні згорнутого рядка, ні заголовка.
    await expect(page.locator(PANEL)).toHaveCount(0);
    await expect(page.locator(COLLAPSED)).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Дані про авто" })).toHaveCount(0);

    // 🔴 І передусім — жодного слова з колишнього рядка про не-авто: власник
    // продукту зняв саме його, а не лише рамку навколо.
    await expect(page.getByText(/Це оголошення не про авто/)).toHaveCount(0);
    await expect(page.getByText(/не про легкове авто/)).toHaveCount(0);
    await expect(page.getByText(/реєстру транспортних засобів/i)).toHaveCount(0);

    // ⚠️ І ніякої атрибуції: показаних даних реєстру тут немає взагалі.
    await expect(page.getByText(/CC BY 4\.0/)).toHaveCount(0);
  });

  test("🔴 без VIN лишається один рядок, який каже, що перевірити нічим", async ({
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

    // 🔴 Головне твердження: панель **не зникає й не мовчить**. Мовчазне
    // зникнення читалося б як «з авто все гаразд» — найгірша з можливих
    // неправд у цій панелі. Але тепер від неї лишається один рядок.
    await expect(panel).toHaveAttribute("data-status", "no_vin");
    await expect(panel).toHaveAttribute("data-collapsed", "true");
    const line = panel.locator(COLLAPSED);
    await expect(line).toBeVisible();
    await expect(line).toContainText(/Продавець не вказав VIN/);
    // ⚠️ Рядок мусить назвати **обидва** джерела, які лишилися неперевіреними:
    // аукціонний блок зник разом із рештою, і якщо його тут не згадати,
    // зникнення стане мовчазним.
    await expect(line).toContainText(/реєстром МВС/);
    await expect(line).toContainText(/аукціон/i);

    // І це не помилка: жодного слова про збій, і кнопки «спробувати ще» теж.
    await expect(panel.getByText(/не вдалося завантажити|помилка|спробувати ще/i)).toHaveCount(0);
    // І не обіцянка: «чисте» тут не пишуть.
    await expect(panel.getByText(FALSE_ASSURANCE)).toHaveCount(0);

    // Ланцюжка дій і звірки атрибутів у цьому стані немає — звіряти нема з чим.
    await expect(panel.getByRole("heading", { name: "Реєстраційні дії з 2021 року" })).toHaveCount(
      0,
    );
    await expect(panel.getByRole("heading", { name: "Оголошення проти реєстру" })).toHaveCount(0);

    // 🔴 Задача #974: три врізки, кожна про свою порожнечу, зникли. Лишився
    // рядок — і нічого, що пояснювало б ту саму відсутність удруге й утретє.
    await expect(panel.getByTestId("auction-report")).toHaveCount(0);
    await expect(panel.getByRole("heading", { name: "Аукціони США" })).toHaveCount(0);
    await expect(panel.getByText(/Підтвердженого пробігу/)).toHaveCount(0);
    await expect(panel.getByText(/Розшук перевірити не вдалося/)).toHaveCount(0);

    // ⚠️ CC BY 4.0 вимагає атрибуцію до **показаних** даних. Тут не показано
    // жодного значення з реєстру, тож підпис створював би враження, ніби
    // реєстр щось відповів.
    await expect(panel.getByText(/CC BY 4\.0/)).toHaveCount(0);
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
    await expect(panel).toHaveAttribute("data-collapsed", "true");

    const line = panel.locator(COLLAPSED);
    await expect(line).toBeVisible();
    // 🔴 Найнебезпечніший рядок фічі: саме його найлегше прочитати як добру
    // новину, тому він, як і довгий текст до нього, спершу спростовує її.
    await expect(line).toContainText(/Цього VIN немає в реєстрі МВС/);
    await expect(line).toContainText(/це не означає, що з авто все гаразд/);
    // …і пояснює причину: набір веде дії лише з 2021 року.
    await expect(line).toContainText(/з 2021 року/);
    await expect(panel.getByText(FALSE_ASSURANCE)).toHaveCount(0);

    // ⚠️ Атрибуції тут немає — на екрані немає жодного показаного значення з
    // реєстру, а CC BY 4.0 вимагає підпис саме до показаних даних.
    await expect(panel.getByText(/CC BY 4\.0/)).toHaveCount(0);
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

    /*
      🔴 Задача #1055: вміст складений за замовчуванням, і в заголовку лишається
      підпис із числами — щоб було зрозуміло, чи варто клацати. Перевіряємо його
      **до** розгортання: після нього він зникає.
    */
    const summary = panel.getByTestId("vehicle-report-summary");
    await expect(summary).toBeVisible();
    await expect(summary).toContainText("1 розбіжність");
    await expect(summary).toContainText("3 реєстраційні дії");
    // Таблиці звірки на екрані при цьому ще немає — вона під згортанням.
    await expect(panel.getByRole("heading", { name: "Оголошення проти реєстру" })).toBeHidden();

    /*
      🔴 …а атрибуція **вже** є, і це ліцензія, а не смак: підпис покриває два
      набори (МВС і реєстр розшуку Національної поліції), і в складеному стані
      панель уже може показувати вердикт розшуку. Показані дані реєстру без
      атрибуції — порушення CC BY 4.0, тому підпис стоїть поза `<details>`.
    */
    await expect(panel.getByText(/data\.gov\.ua \(CC BY 4\.0\)/)).toBeVisible();

    await expandReport(panel);
    // Розгорнули — підпис із числами більше не потрібен, усе це вже на екрані.
    await expect(summary).toBeHidden();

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

    // Атрибуція CC BY — дослівно з відповіді, вимога ліцензії; у розгорнутому
    // стані вона нікуди не поділася й не продублювалася.
    await expect(panel.getByText(/data\.gov\.ua \(CC BY 4\.0\)/)).toHaveCount(1);

    /*
      🔴 Задача #1055: рядка «Чого в цій панелі немає» разом із абзацом про
      пробіг і ДТП тут більше нема **взагалі** — ні на екрані, ні за підказкою.
      Що в наборі МВС немає колонки пробігу — факт про наше джерело, а не про
      авто людини. Сторож стоїть після розгортання навмисно: під складеним
      `<details>` `toHaveCount(0)` зеленів би й тоді, якби рядок нікуди не зник.
    */
    await expect(panel.getByText("Чого в цій панелі немає")).toHaveCount(0);
    await expect(panel.getByText(/Підтвердженого пробігу/)).toHaveCount(0);
    await expect(panel.getByRole("button", { name: /Чому тут немає пробігу/ })).toHaveCount(0);

    /*
      ⚠️ А свіжість лишається, і лишається саме за підказкою: вона датує
      **показані** дані, і без неї «реєстр каже 2017» читалося б як стан на
      сьогодні, хоч набір публікують із запізненням від 11 днів. Перевіряємо
      обидві половини: що видимий рядок сам щось каже, і що пояснення досяжне.
    */
    await expect(panel.getByText("Джерело даних")).toBeVisible();

    const hint = panel.getByRole("button", { name: /Звідки ці дані/ });
    await expect(hint).toBeVisible();
    await hint.click();
    await expect(page.getByText(/Це не стан на сьогодні/)).toBeVisible();

    // 🔴 Підказка мусить закриватися з клавіатури: відкрита на тач-екрані, вона
    // інакше перекриває те, заради чого людина сюди прийшла.
    await page.keyboard.press("Escape");
    await expect(page.getByText(/Це не стан на сьогодні/)).toHaveCount(0);
  });

  /**
   * 🔴 Підказка, яку не відкрити пальцем, — це пояснення, якого для половини
   * користувачів не існує. Тому примітив побудований на `Popover`, а не на
   * hover-тултіпі (`@base-ui/react/tooltip` відкривається лише на hover і
   * focus), і цей тест — сторож саме цього рішення: він не наводить курсор, а
   * **тапає**.
   *
   * ⚠️ Власний контекст із `hasTouch`, а не `signedIn`: у спільному проєкті
   * `Desktop Chrome` тач вимкнено, і `tap()` там падає ще до того, як дійде до
   * розмітки. Ставити `hasTouch` на весь проєкт було б гірше — решта тестів
   * почала б ганятися в режимі, у якому вони нічого не перевіряють.
   *
   * ⚠️ Підказка тут — про **свіжість** набору. Донедавна тест тапав по підказці
   * «чому немає пробігу»; її прибрали разом із самим рядком (задача #1055), і
   * сторож переїхав на ту, що лишилася. Предмет перевірки — примітив
   * (`components/ui/tooltip.tsx`), а не текст усередині, тож переїзд його не
   * послаблює; але панель має лишатися **хоч одна** підказка, інакше цей тест
   * треба переносити на іншу сторінку, а не видаляти.
   */
  test("🔴 підказку видно з клавіатури й на тач-екрані, а не лише під курсором", async ({
    browser,
    baseURL,
    account,
  }) => {
    const vin = uniqueVin("TT");
    await seedVehicleRegistrations([
      {
        vin,
        registeredOn: "2022-05-05",
        operCode: 315,
        brand: "MAZDA",
        model: "6",
        makeYear: 2016,
      },
    ]);
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Mazda 6",
      params: { vin, brand: "Mazda", model: "6", year: 2016 },
    });

    // Телефон, а не вузьке вікно десктопа: на екрані 390 px підказка ще й
    // мусить нікуди не виїхати, і `collisionPadding` примітиву — частина того,
    // що тут перевіряється.
    const context = await browser.newContext({
      baseURL,
      hasTouch: true,
      isMobile: true,
      viewport: { width: 390, height: 844 },
    });
    const page = await context.newPage();

    try {
      await signIn(page, account.email, account.password);
      const panel = await openReport(page, listingId);
      await expect(panel).toHaveAttribute("data-status", "found");
      // ⚠️ Підказка про свіжість — усередині згортання (задача #1055), тож без
      // розгортання її тригера в DOM видимим не буде, і `tap()` упав би на
      // невидимому елементі, а не на поломці примітиву.
      await expandReport(panel);

      const hint = panel.getByRole("button", { name: /Звідки ці дані/ });

      // Тап — не наведення курсора. `force` не передаємо навмисно: область
      // натискання розширена до 24 px, і якщо вона зіщулиться до самого
      // значка, Playwright це побачить.
      await hint.tap();
      await expect(page.getByText(/публікують із запізненням/i)).toBeVisible();

      // 🔴 Відкрита підказка мусить закриватися: на телефоні вона перекриває
      // те, заради чого людина сюди прийшла.
      await page.keyboard.press("Escape");
      await expect(page.getByText(/публікують із запізненням/i)).toHaveCount(0);

      // Клавіатура: фокус на тригері + Enter. Значок мусить бути справжньою
      // кнопкою, а не `<span>` із обробником.
      await hint.focus();
      await page.keyboard.press("Enter");
      await expect(page.getByText(/публікують із запізненням/i)).toBeVisible();
    } finally {
      await context.close();
    }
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

    /*
      🔴 **Головний сторож задачі #1055, і в ньому вся її ціна.** Вміст `found`
      тепер складений за замовчуванням, але розшук за згортання не ховається:
      людина, яка не клацнула, інакше купила б крадене авто, а ми знали й
      промовчали. Тому — жодного `expandReport()` перед цими рядками, і
      перевірка, що `<details>` справді закритий: із розгорнутою панеллю тест
      зеленів би незалежно від того, пришпилений сигнал чи ні.
    */
    const details = panel.locator("[data-testid='vehicle-report-details']");
    await expect(details).not.toHaveAttribute("open", "");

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

    // ⚠️ І після розгортання врізка лишається однією, а не дублюється: вона
    // намальована в `<summary>` і не повторюється в тілі `<details>`.
    await expandReport(panel);
    await expect(panel.getByTestId("vehicle-report-wanted")).toHaveCount(1);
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

    /*
      🔴 Вибракування — другий за силою негативний сигнал, і за згортання воно
      теж не ховається (задача #1055): «формально авто вже не існує» під клік
      прочиталося б як дрібна довідка. Тому без `expandReport()`, і зі
      перевіркою, що `<details>` справді закритий.
    */
    await expect(panel.locator("[data-testid='vehicle-report-details']")).not.toHaveAttribute(
      "open",
      "",
    );
    await expect(panel.getByText("Знято з обліку через вибракування")).toBeVisible();
    await expect(panel.getByText(/формально його вже не існує/)).toBeVisible();

    // …і не дублюється після розгортання.
    await expandReport(panel);
    await expect(panel.getByTestId("vehicle-report-scrapped")).toHaveCount(1);
  });

  /**
   * 🔴 Аукціонний блок при `no_data` зникає повністю — прямий наказ власника
   * продукту (задача #974). Лота немає → про аукціони не згадуємо взагалі.
   *
   * ⚠️ Це стан, у якому панель **розгорнута**: реєстр щось знайшов, а сховище
   * лотів мовчить. Саме тут зникнення найпомітніше, і саме тут його найлегше
   * було б прочитати як «аукціонів не було» — якби поруч не стояв
   * `MISSING_DATA_NOTE` про те, чого ми не знаємо взагалі.
   */
  test("🔴 без аукціонного лоту блок аукціонів зникає без пояснень", async ({
    signedIn: page,
    account,
  }) => {
    const vin = uniqueVin("NA");
    await seedVehicleRegistrations([
      {
        vin,
        registeredOn: "2023-03-15",
        operCode: 315,
        brand: "HONDA",
        model: "CR-V",
        makeYear: 2019,
      },
    ]);
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Honda CR-V",
      params: { vin, brand: "Honda", model: "CR-V", year: 2019 },
    });

    const panel = await openReport(page, listingId);
    await expect(panel).toHaveAttribute("data-status", "found");

    /*
      🔴 Розгортаємо **до** сторожів на відсутність (задача #1055): під складеним
      `<details>` `toHaveCount(0)` зеленів би на будь-якій поломці — блоку
      «немає» просто тому, що його не розгорнули. Саме цей тест від такого
      зеленіння втратив би весь сенс.
    */
    await expandReport(panel);

    // Вміст є — реєстр таки відповів.
    await expect(
      panel.getByRole("heading", { name: "Реєстраційні дії з 2021 року" }),
    ).toBeVisible();

    // …а аукціонів на ній немає взагалі: ні заголовка, ні абзацу, ні рамки.
    await expect(panel.getByTestId("auction-report")).toHaveCount(0);
    await expect(panel.getByRole("heading", { name: "Аукціони США" })).toHaveCount(0);
    await expect(panel.getByText(/Про аукціони цього авто ми нічого не знаємо/)).toHaveCount(0);
    await expect(panel.getByText(/bidfax/i)).toHaveCount(0);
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
 *
 * 🔴 **Обидва тести сіють реєстрацію, і це не декорація.** Із задачі #974
 * панель без записів у реєстрі згортається в один рядок, а вердикту розшуку на
 * екрані немає взагалі — ні `unknown`, ні `not_wanted`. Без `seedVehicle
 * Registrations` ці два тести перевіряли б порожню панель і зеленіли б
 * незалежно від того, що діється з розшуком.
 */
test.describe("Вердикт розшуку залежить від наявності знімка", () => {
  test.describe.configure({ mode: "serial" });

  test("без знімка реєстру — «не знаємо», а не «не в розшуку»", async ({
    signedIn: page,
    account,
  }) => {
    await clearStolenSnapshotMark();
    const vin = uniqueVin("UK");
    await seedVehicleRegistrations([
      {
        vin,
        registeredOn: "2022-07-19",
        operCode: 315,
        brand: "RENAULT",
        model: "MEGANE",
        makeYear: 2016,
      },
    ]);
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Renault Megane",
      params: { vin, brand: "Renault", model: "Megane", year: 2016 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel).toHaveAttribute("data-wanted", "unknown");
    /*
      ⚠️ `unknown` не пришпилений (задача #1055) — він нічого не стверджує, і
      віддавати йому найвидніше місце панелі означало б віддати його рядку «ми не
      перевіряли». Тому спершу розгортаємо.
    */
    await expandReport(panel);
    /*
      ⚠️ Один рядок замість врізки на пів екрана (задача #974): коли решта
      даних реєстру поряд є, велика врізка під «ми не перевіряли» забирає місце
      в того, що ми таки перевірили. Скоротилася подача — не твердження.
    */
    await expect(panel.getByText(/Перевірку за базою розшуку виконати не вдалося/)).toBeVisible();
    // 🔴 І скорочений рядок так само не має права видати себе за «не в розшуку».
    await expect(panel.getByText(/не стверджуємо/)).toBeVisible();
    await expect(panel.getByText("У реєстрі розшуку цього VIN немає")).toHaveCount(0);
    await expect(panel.getByText(FALSE_ASSURANCE)).toHaveCount(0);
  });

  test("зі знімком і без збігу — «не в розшуку», із застереженням про свіжість", async ({
    signedIn: page,
    account,
  }) => {
    await markStolenSnapshotImported();
    const vin = uniqueVin("NW");
    await seedVehicleRegistrations([
      {
        vin,
        registeredOn: "2022-07-19",
        operCode: 315,
        brand: "RENAULT",
        model: "MEGANE",
        makeYear: 2016,
      },
    ]);
    const listingId = await seedVehicleListing({
      userId: account.id,
      title: "Renault Megane",
      params: { vin, brand: "Renault", model: "Megane", year: 2016 },
    });

    const panel = await openReport(page, listingId);

    await expect(panel).toHaveAttribute("data-wanted", "not_wanted");
    /*
      ⚠️ «Не в розшуку» — добра новина, і вона за клік ховається (задача #1055).
      Помилка тут несиметрична: не побачити «в розшуку» коштує людині авто, не
      побачити «не в розшуку» не коштує нічого — тому пришпилений лише перший.
    */
    await expect(panel.getByText("У реєстрі розшуку цього VIN немає")).toBeHidden();
    await expandReport(panel);
    await expect(panel.getByText("У реєстрі розшуку цього VIN немає")).toBeVisible();
    // Навіть у «зеленому» стані панель не обіцяє більше, ніж перевірила.
    await expect(panel.getByText(/Знімок не\s+оновлюється щохвилини/)).toBeVisible();
  });
});
