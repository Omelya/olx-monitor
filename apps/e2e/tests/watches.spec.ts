import { createAccount } from "../src/backend";
import { seedNotification, seedWatch } from "../src/db";
import { pickSelect, serverAction } from "../src/ui";
import { expect, test } from "../src/fixtures";

/**
 * Розділ «Стеження»: список, три статуси, редагування, вимкнення, видалення —
 * і помилки посилання, які перевіряються через справжню форму.
 *
 * ## 🔴 Чому створення стеження тут не проходить через UI
 *
 * `POST /watches` — **єдиний ендпоінт API, який ходить у чужий сервіс**: він
 * розбирає посилання, питає OLX, чи оголошення живе, і лише тоді пише рядок
 * (README, розділ про створення). Прогін тестів не має слати трафік у чужий
 * продакшн, а живий OLX ще й недетермінований: оголошення, за яким тест
 * стежив би вчора, сьогодні зняте. Це те саме правило, через яке довідники
 * сіються зі снімків (`scripts/seed_e2e_dictionaries.py`), а історія
 * сповіщень пишеться прямо в Postgres.
 *
 * Тому щасливий шлях сіється в базу (`seedWatch` у `src/db.ts`), а через
 * форму перевіряється те, що **офлайнове й тому детерміноване**: п'ять
 * помилок посилання спрацьовують у `parse_offer_id()` (`app/olx/links.py`)
 * **до** будь-якого походу в мережу. Це й найцінніше тут: такий тест стереже
 * весь ланцюг кодів — від `OlxLinkError` на бекенді через конверт помилок і
 * `lib/watches/errors.ts` аж до тексту під полем.
 *
 * Два стани стеження через API не отримати взагалі: у `gone` і `deleted`
 * рядок переводить прохід воркера після 410 від OLX і кінця відстрочки. А
 * саме на них тримається половина сторінки.
 *
 * Тести самодостатні: кожен створює свого користувача й свої дані.
 */

test.describe("Стеження: список і статуси", () => {
  test("порожній список пояснює, чим стеження відрізняється від фільтра", async ({
    signedIn: page,
  }) => {
    await page.goto("/watches");

    await expect(page.getByRole("heading", { name: "Поки що жодного стеження" })).toBeVisible();
    // Форма стоїть над списком, тож кнопки-заглушки в порожньому стані немає
    // навмисно — вести нікуди, усе вже на екрані.
    await expect(page.getByLabel("Посилання на оголошення")).toBeVisible();

    await page.screenshot({ path: "screenshots/nw562-watches-empty.png", fullPage: true });
  });

  /**
   * Три статуси мають читатися **різно** — це суть сторінки.
   *
   * Сіються всі три одразу саме тому, що головне тут — різниця між ними, а не
   * кожен окремо: `gone` без врізки «перевіряємо ще 24 години» виглядає
   * завислим, а `deleted` без пояснення — як втрачені дані.
   */
  test("три статуси підписані по-різному, і в `deleted` немає олівця", async ({
    signedIn: page,
    account,
  }) => {
    await seedWatch({
      userId: account.id,
      title: "Стежимо: Canon EOS R6 Mark II",
      price: 62000,
      currency: "UAH",
      ageSeconds: 30,
    });
    await seedWatch({
      userId: account.id,
      title: "Знято: Sony A7 IV",
      price: 74000,
      currency: "UAH",
      status: "gone",
      ageSeconds: 20,
    });
    await seedWatch({
      userId: account.id,
      title: "Видалено: Fujifilm X-T5",
      price: 52000,
      currency: "UAH",
      status: "deleted",
      ageSeconds: 10,
    });

    await page.goto("/watches");

    await expect(page.getByText("Стежимо", { exact: true })).toBeVisible();
    await expect(page.getByText("Знято з публікації", { exact: true })).toBeVisible();
    await expect(page.getByText("Видалено", { exact: true })).toBeVisible();

    // 🔴 Те, чого людина не знає сама: у `gone` перевірки тривають, і стеження
    // не зависло.
    await expect(page.getByText(/перевіряємо ще 24 години/)).toBeVisible();
    // А `deleted` лишається в списку — щоб історія сповіщень не втратила джерело.
    await expect(page.getByText(/Картку лишаємо/)).toBeVisible();

    // Олівця в `deleted` немає навмисно: бекенд відповів би 409 `watch_deleted`
    // на будь-яке поле, крім `is_active`, тож кнопка вела б у гарантовану помилку.
    await expect(
      page.getByRole("button", { name: "Редагувати стеження за «Стежимо: Canon EOS R6 Mark II»" }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Редагувати стеження за «Видалено: Fujifilm X-T5»" }),
    ).toBeHidden();
    // А от видалити й вимкнути можна навіть його — інакше людині лишалося б
    // тільки викинути рядок разом з історією.
    await expect(
      page.getByRole("button", { name: "Видалити стеження за «Видалено: Fujifilm X-T5»" }),
    ).toBeVisible();

    // 🔴 Підзаголовок не має обіцяти перевірок тому, хто їх уже ніколи не
    // отримає. Лічильник рахує `deleted` як активне навмисно — так само рахує
    // `WatchService.count_active`, і саме за цим числом відмовить ліміт, — а
    // от «перевіряємо зміни ціни…» на такому списку суперечило б картці, у
    // якій написано «перевірки завершено».
    await expect(page.getByText("3 з 3 активні. Перевіряємо зміни ціни")).toBeVisible();

    await page.screenshot({ path: "screenshots/nw562-watches-statuses.png", fullPage: true });
  });

  test("у списку видно період, прапорці й ціну", async ({ signedIn: page, account }) => {
    await seedWatch({
      userId: account.id,
      title: "Nikon Z6 II — тільки про ціну",
      price: 41000,
      currency: "UAH",
      checkIntervalSeconds: 900,
      notifyContent: false,
      notifyRemoved: false,
    });

    await page.goto("/watches");

    // Пробіл у числі — нерозривний (`lib/format.ts`), тож рядком це не
    // шукається: регулярка з `\s` бере обидва варіанти.
    await expect(page.getByText(/41\s000\sгрн/)).toBeVisible();
    await expect(page.getByText("кожні 15 хвилин")).toBeVisible();
    // Показуються тільки увімкнені прапорці: рядок про те, чого не буде,
    // людині нічого не дає.
    await expect(page.getByText("ціна", { exact: true })).toBeVisible();
    await expect(page.getByText("опис і заголовок", { exact: true })).toBeHidden();
    await expect(page.getByText("зняття", { exact: true })).toBeHidden();
  });

  test("чуже стеження в списку не видно", async ({ signedIn: page, account }) => {
    await seedWatch({ userId: account.id, title: "Моє стеження", price: 100, currency: "UAH" });

    // Другий користувач створюється тут же — фікстура дає рівно одного, а
    // ізоляція перевіряється саме парою.
    const stranger = await createAccount("watches-stranger");
    await seedWatch({ userId: stranger.id, title: "Чуже стеження", price: 200, currency: "UAH" });

    await page.goto("/watches");

    await expect(page.getByRole("link", { name: "Моє стеження" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Чуже стеження" })).toBeHidden();
  });
});

test.describe("Стеження: керування карткою", () => {
  test("редагування міняє період і прапорці", async ({ signedIn: page, account }) => {
    await seedWatch({
      userId: account.id,
      title: "Leica Q3 — перевіряємо щогодини",
      price: 210000,
      currency: "UAH",
      checkIntervalSeconds: 3600,
    });

    await page.goto("/watches");
    // ⚠️ Форма створення стоїть **над списком** і нікуди не зникає, тож у
    // «Ціни змінилася» на сторінці два прапорці — її і форми редагування.
    // Тому все, що стосується правки, шукається всередині самої картки; той
    // самий прийом, що в `filter-summary.spec.ts`.
    const card = page.getByRole("listitem").filter({ hasText: "Leica Q3" }).first();
    await card
      .getByRole("button", { name: "Редагувати стеження за «Leica Q3 — перевіряємо щогодини»" })
      .click();

    await pickSelect(card, "Як часто перевіряти", "раз на добу");
    // ⚠️ За роллю, а не `getByLabel`: Base UI малює прапорець двома вузлами —
    // видимим `role="checkbox"` і схованим `<input aria-hidden>` під тим самим
    // підписом, — тож пошук за підписом знаходить обидва й падає на strict mode.
    await card.getByRole("checkbox", { name: "Ціна змінилася" }).uncheck();
    await card.getByRole("button", { name: "Зберегти зміни" }).click();

    await expect(page.getByText("Зміни збережено")).toBeVisible();
    // Перевіряється не тост, а те, що поїхало в API й повернулося в список.
    await expect(card.getByText("раз на добу")).toBeVisible();
    await expect(card.getByText("ціна", { exact: true })).toBeHidden();
    await expect(card.getByText("опис і заголовок", { exact: true })).toBeVisible();

    await page.screenshot({ path: "screenshots/nw562-watch-edited.png", fullPage: true });
  });

  test("знятий останній прапорець форма не пускає далі", async ({ signedIn: page, account }) => {
    await seedWatch({
      userId: account.id,
      title: "Стеження, яке хочуть замовкнути",
      price: 3000,
      currency: "UAH",
    });

    await page.goto("/watches");
    // Знову всередині картки: прапорці форми створення називаються так само.
    const card = page.getByRole("listitem").filter({ hasText: "замовкнути" }).first();
    await card
      .getByRole("button", { name: "Редагувати стеження за «Стеження, яке хочуть замовкнути»" })
      .click();

    // За роллю з тієї ж причини, що й у тесті вище: під підписом прапорця
    // Base UI тримає два вузли.
    await card.getByRole("checkbox", { name: "Ціна змінилася" }).uncheck();
    await card.getByRole("checkbox", { name: "Змінився опис або заголовок" }).uncheck();
    await card.getByRole("checkbox", { name: "Оголошення зняли або воно повернулося" }).uncheck();

    // Підказка з'являється в момент зняття останнього прапорця, ще до відправки:
    // бекенд відповів би 409 `watch_no_notifications`, але ТЗ вимагає сказати
    // це в формі.
    await expect(card.getByText(/Оберіть хоча б одну подію/)).toBeVisible();

    await card.getByRole("button", { name: "Зберегти зміни" }).click();
    // Форма лишилася відкритою, а зміни не поїхали.
    await expect(page.getByText("Зміни збережено")).toBeHidden();
    await expect(card.getByRole("button", { name: "Зберегти зміни" })).toBeVisible();
  });

  test("перемикач призупиняє стеження", async ({ signedIn: page, account }) => {
    await seedWatch({
      userId: account.id,
      title: "Стеження на паузу",
      price: 1500,
      currency: "UAH",
      checkIntervalSeconds: 900,
    });

    await page.goto("/watches");
    // 🔴 Очікування ставиться **до** кліка, і це не перестраховка.
    //
    // Перемикач малює новий стан оптимістично (`useOptimistic` у
    // `watch-card.tsx`), тож обидва твердження нижче справджуються ще до того,
    // як Server Action доїде до API. `page.reload()` одразу після них
    // скасовував запит, що лишався в польоті: сторінка перечитувалась зі
    // старим `is_active`, «Призупинено» не з'являлося ніколи — і тест падав на
    // 20-секундному очікуванні після `reload()`, тобто на два кроки далі від
    // місця гонки. Спостережуваний наслідок тут рівно один — відповідь екшена;
    // її й чекаємо (`serverAction` у `src/ui.ts`).
    const paused = serverAction(page);
    await page.getByRole("switch", { name: "Призупинити стеження за «Стеження на паузу»" }).click();

    await expect(page.getByText("Призупинено", { exact: true })).toBeVisible();
    // Замість періоду — «призупинено»: перевірок більше не буде, і показувати
    // «кожні 15 хвилин» означало б обіцяти те, чого не станеться.
    await expect(page.getByText("призупинено", { exact: true })).toBeVisible();

    await paused;

    // Стан переживає перезавантаження — тобто поїхав у API, а не лишився
    // оптимістичним у браузері.
    await page.reload();
    await expect(page.getByText("Призупинено", { exact: true })).toBeVisible();
    await expect(
      page.getByRole("switch", { name: "Відновити стеження за «Стеження на паузу»" }),
    ).toBeVisible();
  });

  test("видалення прибирає картку зі списку", async ({ signedIn: page, account }) => {
    await seedWatch({ userId: account.id, title: "Зайве стеження", price: 700, currency: "UAH" });
    await seedWatch({
      userId: account.id,
      title: "Потрібне стеження",
      price: 800,
      currency: "UAH",
    });

    await page.goto("/watches");
    await page.getByRole("button", { name: "Видалити стеження за «Зайве стеження»" }).click();

    // Діалог, а не проста кнопка: дія незворотна й забирає історію сповіщень
    // про це оголошення.
    await expect(page.getByRole("heading", { name: "Видалити стеження?" })).toBeVisible();
    await expect(page.getByText(/зникне зі списку разом з історією/)).toBeVisible();
    await page.getByRole("button", { name: "Видалити", exact: true }).click();

    await expect(page.getByText("Стеження видалено")).toBeVisible();
    await expect(page.getByRole("link", { name: "Зайве стеження" })).toBeHidden();
    await expect(page.getByRole("link", { name: "Потрібне стеження" })).toBeVisible();
  });
});

/**
 * Найцінніший e2e цієї сторінки — і єдиний, який іде через справжню форму.
 *
 * П'ять кодів помилки посилання розрізняються в `parse_offer_id()` **до**
 * будь-якого запиту в мережу, тож шлях цілком офлайновий і цілком
 * детермінований. Перевіряє він рівно те, що не перевірить ні юніт-тест
 * бекенда, ні юніт-тест фронтенда: що код доїхав від `app/olx/links.py` через
 * конверт помилок і `lib/watches/errors.ts` до тексту на екрані — і що
 * **різним причинам відповідає різний текст**, а не спільне «невірне
 * посилання».
 */
test.describe("Стеження: помилки посилання через форму", () => {
  test("сторінка пошуку — не оголошення, і про це сказано прямо", async ({ signedIn: page }) => {
    await page.goto("/watches");

    // Справжня адреса видачі OLX: саме її людина копіює найчастіше.
    await page
      .getByLabel("Посилання на оголошення")
      .fill("https://www.olx.ua/uk/elektronika/foto/kiev/");
    await page.getByRole("button", { name: "Стежити за оголошенням" }).click();

    // Помилка осідає **під полем**, а не банером: виправляти треба рівно те,
    // що в ньому.
    await expect(page.getByText(/Це посилання на сторінку пошуку або категорію/)).toBeVisible();
    // І поруч — приклад того, що треба вставити замість цього.
    await expect(page.getByText(/iphone-15-pro-ID10X2ds\.html/)).toBeVisible();
    // Список лишився порожнім: рядок не створився.
    await expect(page.getByRole("heading", { name: "Поки що жодного стеження" })).toBeVisible();

    await page.screenshot({ path: "screenshots/nw562-link-not-an-offer.png", fullPage: true });
  });

  test("olx.pl — інша помилка, а не та сама", async ({ signedIn: page }) => {
    await page.goto("/watches");

    // Це посилання **декодувалося б** і в нас: схема кодування id в усіх країн
    // OLX однакова. Але id-простори не пов'язані, тож мовчки піти з тим id в
    // український API означало б завести стеження за випадковим чужим
    // оголошенням — і саме тому відмова тут окрема й голосна.
    await page
      .getByLabel("Посилання на оголошення")
      .fill("https://www.olx.pl/d/oferta/iphone-15-pro-ID10X2ds.html");
    await page.getByRole("button", { name: "Стежити за оголошенням" }).click();

    await expect(page.getByText(/Це OLX іншої країни/)).toBeVisible();
    await expect(page.getByText(/Знайдіть це оголошення на olx\.ua/)).toBeVisible();
    // Головне: текст **не той самий**, що для сторінки пошуку.
    await expect(page.getByText(/Це посилання на сторінку пошуку або категорію/)).toBeHidden();

    await page.screenshot({ path: "screenshots/nw562-link-foreign-country.png", fullPage: true });
  });

  test("не-OLX узагалі — третій текст", async ({ signedIn: page }) => {
    await page.goto("/watches");

    await page.getByLabel("Посилання на оголошення").fill("https://www.ria.com/uk/some-offer/");
    await page.getByRole("button", { name: "Стежити за оголошенням" }).click();

    await expect(page.getByText(/Це посилання не на OLX/)).toBeVisible();
    await expect(page.getByText(/Це OLX іншої країни/)).toBeHidden();
  });

  test("порожнє поле не доходить до API", async ({ signedIn: page }) => {
    await page.goto("/watches");

    // `noValidate` на формі: браузер її не зупиняє, зупиняє zod-схема — і
    // повідомлення те саме, що показав би бекенд кодом `olx_link_empty`, лише
    // без походу в мережу.
    await page.getByRole("button", { name: "Стежити за оголошенням" }).click();

    await expect(page.getByText("Вставте посилання на оголошення")).toBeVisible();
  });
});

test.describe("Стеження: зв'язок з історією", () => {
  /**
   * Підпис джерела в історії веде на сторінку стеження.
   *
   * До появи `/watches` це був глухий підпис — вести не було куди. Тепер
   * `source.id` (він приїжджав з API з самого початку) перетворюється на
   * якір, і перевіряти тут треба саме перехід: що клік доводить людину до
   * потрібної картки, а не просто відкриває список.
   */
  test("з картки історії можна перейти на стеження", async ({ signedIn: page, account }) => {
    // Без `filterId` джерелом події стає стеження — рядок `listing_watches`
    // створює сама `seedNotification`.
    await seedNotification({
      userId: account.id,
      title: "Стеження: ціна змінилася — Canon EOS R6",
      price: 27800,
      currency: "UAH",
      type: "price_change",
      eventKey: "29500.00→27800.00 UAH",
    });

    await page.goto("/history");
    await page.getByRole("link", { name: "стеження за оголошенням" }).click();

    await expect(page).toHaveURL(/\/watches#watch-\d+$/);
    await expect(page.getByRole("heading", { name: "Стеження", exact: true })).toBeVisible();
    // Якір веде саме до тієї картки, а не просто на сторінку.
    const watchId = new URL(page.url()).hash.replace("#", "");
    await expect(page.locator(`#${watchId}`)).toBeVisible();

    await page.screenshot({ path: "screenshots/nw562-history-to-watch.png", fullPage: true });
  });
});
