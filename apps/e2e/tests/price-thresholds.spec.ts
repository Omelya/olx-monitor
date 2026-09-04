import { createFilter, listFilters, listWatches } from "../src/backend";
import { seedWatch } from "../src/db";
import { expect, test } from "../src/fixtures";
import { expandSection, serverAction } from "../src/ui";

/**
 * Пороги ціни у формах: два пороги зниження у фільтра й цільова ціна у
 * стеження.
 *
 * Чисті функції за цими полями вже перевірені юніт-тестами
 * (`apps/web/test/price-thresholds.test.ts`, 17 перевірок: схема, нормалізація
 * коми, `formatDecimal`). Тут навмисно **не** повторюється жодна з них — тут
 * перевіряється рівно те, чого юніт-тест не бачить: **контракт форми з API**.
 * Між схемою й базою лежить чотири ланки — тіло запиту, PUT/PATCH-семантика
 * бекенда, `Decimal` у Postgres і зворотне заповнення полів, — і кожна ламає
 * поріг мовчки.
 *
 * 🔴 Головне правило, заради якого цей файл існує: **порожнє поле — це `null`,
 * а не нуль**. Для фільтра `null` означає «дефолт сервісу» (5 % / 500 ₴), для
 * стеження — «порога немає». Варто цій ланці десь по дорозі перетворити
 * порожній рядок на `0`, і застосунок мовчки почав би поводитися навпаки:
 * фільтр слав би кожну зміну ціни, а стеження — замовкло б назавжди. Помітно
 * це стає за тиждень, і не в тесті, а в пошті користувача.
 *
 * Числа тут скрізь **рядки**, і це теж частина контракту: на бекенді
 * `Decimal`, а прохід через подвійну точність додав би похибку рівно там, де
 * вирішується доля сповіщення. Тому в перевірках `"7.50"`, а не `7.5`.
 */

const PERCENT = "Від, %";
const AMOUNT = "Або від, грошей";

/** Заголовок згорнутої секції, у якій живуть обидва пороги. */
const DROP_SECTION = "Коли писати про зниження ціни";

test.describe("Пороги зниження ціни у фільтра", () => {
  /**
   * Round-trip: набране у формі → API → назад у форму → знову API.
   *
   * Останній крок («відкрив і зберіг») тут не зайвий: `PUT /filters/{id}`
   * замінює редаговані поля цілком, і не передане поле означає `null`, тобто
   * «дефолт сервісу». Форма, яка забула покласти пороги в тіло запиту,
   * стерла б їх — без жодної помилки на екрані.
   */
  test("набрані пороги доїжджають до API й повертаються у форму", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("iPhone із власним порогом");
    await page.getByLabel("Пошуковий запит").fill("iphone 15");

    // Пороги зниження — власна згорнута секція форми.
    await expandSection(page, DROP_SECTION);
    // Кома, а не крапка: на цифровому блоці це та сама клавіша, і саме так
    // число набирає більшість. Схема нормалізує її в крапку — але перевірити
    // варто не схему (це вже зробив юніт-тест), а що нормалізоване значення
    // доїхало до бази.
    await page.getByLabel(PERCENT, { exact: true }).fill("7,5");
    await page.getByLabel(AMOUNT, { exact: true }).fill("1200");

    // Форма зберігає через Server Action, а перехід на `/filters` іде вже
    // в його `.then()`. Дочекатися відповіді екшену — інакше перевірка URL
    // (і читання з API) гониться з ще незавершеним записом.
    const created0 = serverAction(page);
    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await created0;
    await expect(page).toHaveURL(/\/filters$/);

    const [created] = await listFilters(account);
    // Рядки з двома знаками — так їх зберігає `Numeric(5,2)`/`Numeric(12,2)`.
    expect(created?.price_drop_min_percent).toBe("7.50");
    expect(created?.price_drop_min_amount).toBe("1200.00");
    // Пороги — власні колонки фільтра, а не частина запиту до OLX: у `params`
    // їм робити нічого (те саме структурне правило, що з `exclude_words`).
    expect(created?.params).not.toHaveProperty("price_drop_min_percent");

    await page.goto(`/filters/${created!.id}`);
    await expandSection(page, DROP_SECTION);

    // Не `"7.50"`: `formatDecimal` зрізає хвостові нулі, бо людина набирала
    // «7,5», а не «7.50», і побачити в полі щось інше — означає не впізнати
    // власне число.
    await expect(page.getByLabel(PERCENT, { exact: true })).toHaveValue("7.5");
    await expect(page.getByLabel(AMOUNT, { exact: true })).toHaveValue("1200");
    await page.screenshot({ path: "screenshots/nw716-filter-price-drop.png", fullPage: true });

    const savedAction = serverAction(page);
    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await savedAction;
    await expect(page).toHaveURL(/\/filters$/);

    const [saved] = await listFilters(account);
    expect(saved?.price_drop_min_percent).toBe("7.50");
    expect(saved?.price_drop_min_amount).toBe("1200.00");
  });

  /**
   * Нуль — не «вимкнути поріг», а помилка. «Вимкнути» — це порожнє поле.
   *
   * Перевіряється тут не текст повідомлення (його стереже юніт-тест), а те,
   * **де воно опинилося**: повідомлення має бути прив'язане до самого поля
   * через `aria-describedby`, тобто читатися під ним. Форма, яка пропустила б
   * нуль на бекенд, показала б натомість 422 у банері зверху — людина бачила б
   * «щось не так», не знаючи, у якому з двох порогів.
   */
  test("нуль у порозі — помилка під полем, а не 422 у банері", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(
      account,
      "Фільтр із порогом",
      { query: "ноутбук" },
      { price_drop_min_percent: "10.00" },
    );

    await page.goto(`/filters/${filter.id}`);
    await expandSection(page, DROP_SECTION);
    await expect(page.getByLabel(PERCENT, { exact: true })).toHaveValue("10");

    await page.getByLabel(PERCENT, { exact: true }).fill("0");
    await page.getByRole("button", { name: "Зберегти зміни" }).click();

    await expect(page.getByLabel(PERCENT, { exact: true })).toHaveAccessibleDescription(
      /Поріг у відсотках: має бути більшим за нуль/,
    );
    await page.screenshot({ path: "screenshots/nw716-filter-price-drop-zero.png", fullPage: true });

    // Форма лишилася на місці — редагування не завершилося.
    await expect(page).toHaveURL(new RegExp(`/filters/${filter.id}$`));
    // І головне: до бекенда нуль не поїхав, тож збережений поріг цілий. Інакше
    // невдала спроба правки коштувала б людині вже налаштованого фільтра.
    const [saved] = await listFilters(account);
    expect(saved?.price_drop_min_percent).toBe("10.00");
  });
});

test.describe("Цільова ціна стеження", () => {
  /**
   * Поріг видно на самій картці, і видно **числом**.
   *
   * Ярлик «ціна нижче N» — єдине місце, де людина бачить, що поріг узагалі
   * задано. Без нього стеження, яке мовчить, виглядає зламаним, а не
   * налаштованим.
   */
  test("задана цільова ціна перетворює ярлик «ціна» на «ціна нижче N»", async ({
    signedIn: page,
    account,
  }) => {
    await seedWatch({
      userId: account.id,
      title: "Canon EOS R6 — чекаємо на знижку",
      price: 21000,
      currency: "UAH",
    });

    await page.goto("/watches");
    // Усе всередині картки: форма створення стоїть над списком і має поле з
    // тим самим призначенням (там воно підписане просто «Цільова ціна» — без
    // валюти, бо оголошення ще невідоме).
    const card = page.getByRole("listitem").filter({ hasText: "Canon EOS R6" }).first();
    await expect(card.getByText("ціна", { exact: true })).toBeVisible();

    await card
      .getByRole("button", { name: "Редагувати стеження за «Canon EOS R6 — чекаємо на знижку»" })
      .click();
    // Валюта в підписі — з самого оголошення: поріг порівнюється тільки з нею.
    await card.getByLabel("Цільова ціна, UAH", { exact: true }).fill("18500");
    await card.getByRole("button", { name: "Зберегти зміни" }).click();

    await expect(page.getByText("Зміни збережено")).toBeVisible();
    // Пробіл у числі нерозривний (`lib/format.ts`), тож рядком це не
    // шукається — той самий прийом, що у `watches.spec.ts`.
    await expect(card.getByText(/ціна нижче 18\s500\sгрн/)).toBeVisible();
    // Голого «ціна» більше немає: ярлик не подвоївся, а змінився.
    await expect(card.getByText("ціна", { exact: true })).toBeHidden();

    await page.screenshot({ path: "screenshots/nw716-watch-target-price.png", fullPage: true });

    const [saved] = await listWatches(account);
    expect(saved?.target_price).toBe("18500.00");
    // Валюта їде разом із числом: у БД є CHECK, що вони або обидва є, або
    // обох немає.
    expect(saved?.target_currency).toBe("UAH");
  });

  /**
   * 🔴 Найдорожча перевірка файлу: **порожнє поле прибирає поріг**.
   *
   * `target_price` — єдине поле `PATCH /watches/{id}`, для якого `null`
   * значущий (`_CLEARABLE` у `app/schemas/watch.py`): для решти «не передали»
   * і «передали null» — це «не чіпати». Тобто ланцюг «порожній інпут → `null`
   * у тілі запиту → `NULL` у базі» тримається на одному рядку у формі, і
   * зламати його можна не помітивши: поріг просто перестане прибиратися, а
   * стеження мовчатиме, поки ціна не впаде до старого числа.
   */
  test("очищене поле прибирає поріг, а не лишає старий", async ({ signedIn: page, account }) => {
    await seedWatch({
      userId: account.id,
      title: "Sony A7 IV — поріг більше не потрібен",
      price: 74000,
      currency: "UAH",
    });

    await page.goto("/watches");
    const card = page.getByRole("listitem").filter({ hasText: "Sony A7 IV" }).first();
    const edit = card.getByRole("button", {
      name: "Редагувати стеження за «Sony A7 IV — поріг більше не потрібен»",
    });

    await edit.click();
    await card.getByLabel("Цільова ціна, UAH", { exact: true }).fill("60000");
    await card.getByRole("button", { name: "Зберегти зміни" }).click();
    // Дочекатися саме перемальованої картки, а не тоста: далі форма
    // відкривається знову, і відкрити її треба вже над свіжими даними.
    await expect(card.getByText(/ціна нижче 60\s000\sгрн/)).toBeVisible();

    await edit.click();
    // Поріг видно у формі — з нього й починається «прибрати».
    await expect(card.getByLabel("Цільова ціна, UAH", { exact: true })).toHaveValue("60000");
    await card.getByLabel("Цільова ціна, UAH", { exact: true }).fill("");
    await card.getByRole("button", { name: "Зберегти зміни" }).click();

    // Ярлик повернувся до голого «ціна»: про зміни пишемо, порога немає.
    await expect(card.getByText("ціна", { exact: true })).toBeVisible();
    await expect(card.getByText(/ціна нижче/)).toBeHidden();

    await page.screenshot({ path: "screenshots/nw716-watch-target-cleared.png", fullPage: true });

    const [saved] = await listWatches(account);
    // Саме `null`, а не `"0.00"` і не старі `"60000.00"`.
    expect(saved?.target_price).toBeNull();
    expect(saved?.target_currency).toBeNull();
  });

  /**
   * Форма створення — п'ята й остання форма, якої торкнулася М6, і єдина, яку
   * до API не провести: `POST /watches` розбирає посилання й **питає живий
   * OLX**, чи оголошення на місці (тому в `watches.spec.ts` щасливий шлях і
   * сіється прямо в базу). Тож перевіряється тут те єдине на цьому шляху, що
   * лишається офлайновим, а отже детермінованим: **поганий поріг зупиняє
   * форму ще до мережі**.
   *
   * Посилання навмисно цілком коректне — те саме, яке форма й наводить за
   * приклад. Тобто між тестом і запитом у чужий продакшн стоїть рівно одне:
   * валідація цільової ціни. Якщо вона відв'яжеться від поля, це буде видно
   * тут, а не в логах OLX.
   */
  test("нуль у цільовій ціні зупиняє форму створення до походу в OLX", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/watches");

    await page
      .getByLabel("Посилання на оголошення")
      .fill("https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html");
    // Без валюти в підписі, на відміну від форми редагування: оголошення ще
    // невідоме, а отже невідома й валюта, з якою поріг порівнюватимуть.
    await page.getByLabel("Цільова ціна", { exact: true }).fill("0");
    await page.getByRole("button", { name: "Стежити за оголошенням" }).click();

    await expect(page.getByLabel("Цільова ціна", { exact: true })).toHaveAccessibleDescription(
      /Цільова ціна: має бути більшим за нуль/,
    );
    // Порожній список — доказ, що запиту не було взагалі: інакше стеження або
    // створилося б, або впало на помилці посилання, якої тут немає.
    expect(await listWatches(account)).toHaveLength(0);
    await expect(page.getByRole("heading", { name: "Поки що жодного стеження" })).toBeVisible();
  });
});
