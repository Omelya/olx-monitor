import { createFilter } from "../src/backend";
import { NO_CHANNEL_ERROR, seedNotification, seedNotificationRow } from "../src/db";
import { expect, test } from "../src/fixtures";

/**
 * Розділ «Історія»: чипси-фільтри, пагінація й чотири порожні стани.
 *
 * Сповіщення тут кладуться прямо в базу (`src/db.ts`) — і це свідомий виняток.
 * Штатно їх створює воркер, коли фільтр справді знайшов нове оголошення в OLX;
 * дочекатися цього в тесті означало б і стукати в чужий продакшн, і залежати
 * від того, що там зараз продають. Кожен тест сіє **свої** рядки під свого
 * користувача, тож від вмісту бази нічого не залежить.
 */

test.describe("Історія: порожні стани", () => {
  test("без жодного фільтра пропонує створити фільтр", async ({ signedIn: page }) => {
    await page.goto("/history");

    await expect(page.getByRole("heading", { name: "Історія почнеться з фільтра" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Створити перший фільтр" })).toBeVisible();
  });

  test("із фільтром, але без каналу — пояснює, що надсилати нікуди", async ({
    signedIn: page,
    account,
  }) => {
    await createFilter(account, "Фільтр без каналу");

    await page.goto("/history");

    await expect(page.getByRole("heading", { name: "Надсилати поки нікуди" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Підключити Telegram" })).toBeVisible();
  });

  test("звужена вибірка без збігів — це «нічого не підійшло»", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Є історія");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Активне оголошення",
      price: 1000,
      currency: "UAH",
    });

    await page.goto("/history?listing_status=removed");

    await expect(page.getByRole("heading", { name: "Нічого не підійшло" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Показати всю історію" })).toBeVisible();
  });
});

test.describe("Історія: чипси й пагінація", () => {
  test("чипси звужують список і живуть в URL", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Різні стани");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Ще продається",
      price: 5000,
      currency: "UAH",
      status: "active",
      ageSeconds: 30,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Уже зняли",
      price: 7000,
      currency: "UAH",
      status: "removed",
      ageSeconds: 20,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Подешевшало",
      price: 8000,
      currency: "UAH",
      priceAtNotification: 9500,
      ageSeconds: 10,
    });

    await page.goto("/history");
    // Картка сповіщення — це елемент списку із **заголовком**. Ознака саме
    // така, а не «містить посилання»: чипси-фільтри над списком теж лежать у
    // `<li>` і теж посилання, тож за ними в лічильник потрапили б і вони.
    const items = page.getByRole("listitem").filter({ has: page.getByRole("heading") });
    await expect(page.getByRole("link", { name: "Ще продається" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Уже зняли" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Подешевшало" })).toBeVisible();

    await page.getByRole("link", { name: "Видалені", exact: true }).click();
    await expect(page).toHaveURL(/listing_status=removed/);
    await expect(page.getByRole("link", { name: "Уже зняли" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Ще продається" })).toBeHidden();

    await page.getByRole("link", { name: "Ціна змінилася відтоді", exact: true }).click();
    await expect(page).toHaveURL(/changed=price/);
    await expect(page.getByRole("link", { name: "Подешевшало" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Уже зняли" })).toBeHidden();
    // Значок «Ціна змінилася відтоді» шукається **всередині картки**, а не на
    // всій сторінці: рівно той самий текст носить і активний чипс над списком
    // (вони збігаються навмисно — див. `HISTORY_VIEWS`), тож пошук по документу
    // знайшов би два елементи й упав на strict mode.
    const cheaper = items.filter({ has: page.getByRole("link", { name: "Подешевшало" }) });
    await expect(cheaper.getByText("Ціна змінилася відтоді")).toBeVisible();

    // ⚠️ Чипс «Усі» шукається **всередині своєї смужки**: відколи над нею стоїть
    // ряд вкладок по типу оголошення, підпис «Усі» носять два різні посилання
    // (скинути зріз події й скинути тип), і пошук по документу впав би на
    // strict mode.
    const views = page.getByRole("navigation", { name: "Зрізи історії" });
    await views.getByRole("link", { name: "Усі", exact: true }).click();
    await expect(page).toHaveURL(/\/history$/);
    await expect(items).toHaveCount(3);
  });

  test("стан із URL відновлюється при прямому переході", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Прямий URL");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Зняте оголошення",
      status: "removed",
      price: 100,
      currency: "UAH",
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Живе оголошення",
      price: 200,
      currency: "UAH",
    });

    // Не клік, а саме перехід за адресою: так працює закладка й переслане посилання.
    await page.goto("/history?listing_status=removed");

    await expect(page.getByRole("link", { name: "Зняте оголошення" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Живе оголошення" })).toBeHidden();
    // Підсвічений чипс — теж частина відновленого стану.
    await expect(page.getByRole("link", { name: "Видалені", exact: true })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  test("фільтр за конкретним фільтром звужує вибірку", async ({ signedIn: page, account }) => {
    const wanted = await createFilter(account, "Потрібний фільтр");
    const other = await createFilter(account, "Сторонній фільтр");
    await seedNotification({
      userId: account.id,
      filterId: wanted.id,
      title: "Із потрібного фільтра",
      price: 300,
      currency: "UAH",
    });
    await seedNotification({
      userId: account.id,
      filterId: other.id,
      title: "Із стороннього фільтра",
      price: 400,
      currency: "UAH",
    });

    await page.goto(`/history?filter_id=${wanted.id}`);

    await expect(page.getByRole("link", { name: "Із потрібного фільтра" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Із стороннього фільтра" })).toBeHidden();
  });

  test("пагінація гортає сторінки й лишає позицію в URL", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Багато історії");
    // 25 рядків при сторінці на 20 — рівно один перехід уперед і назад.
    for (let index = 0; index < 25; index += 1) {
      await seedNotification({
        userId: account.id,
        filterId: filter.id,
        title: `Оголошення ${String(index).padStart(2, "0")}`,
        price: 1000 + index,
        currency: "UAH",
        // Найновіше — з найменшим віком, тобто «Оголошення 24» буде першим.
        ageSeconds: (25 - index) * 60,
      });
    }

    await page.goto("/history");
    await expect(page.getByText("1–20 з 25")).toBeVisible();
    await expect(page.getByRole("link", { name: "Оголошення 24" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Оголошення 00" })).toBeHidden();

    await page.getByRole("link", { name: "Старіші" }).click();

    await expect(page).toHaveURL(/offset=20/);
    await expect(page.getByText("21–25 з 25")).toBeVisible();
    await expect(page.getByRole("link", { name: "Оголошення 00" })).toBeVisible();

    await page.getByRole("link", { name: "Новіші" }).click();
    await expect(page).toHaveURL(/\/history$/);
    await expect(page.getByText("1–20 з 25")).toBeVisible();
  });

  test("недоставлене сповіщення пояснює причину, а не лякає помилкою", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Без каналу");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Нікуди не надіслане",
      price: 999,
      currency: "UAH",
      deliveryStatus: "failed",
      // За цим текстом `seedNotification` кладе доставку з машиночитним
      // `failure: "no_channel"` — і UI показує її підказкою, а не червоною
      // помилкою.
      error: NO_CHANNEL_ERROR,
    });

    await page.goto("/history?delivery_status=failed");

    await expect(page.getByRole("link", { name: "Нікуди не надіслане" })).toBeVisible();
    // «Жоден канал», а не «Telegram»: каналів у сервісі вже кілька, і підказка
    // говорить саме про це.
    await expect(page.getByText(/жоден канал ще не підключений/)).toBeVisible();
    await expect(page.getByRole("link", { name: "Підключити канал" })).toBeVisible();
  });
});

test.describe("Історія: джерело події", () => {
  test("подія стеження видима й підписана не як фільтр", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Смартфони");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Знайдено фільтром: iPhone 15 Pro",
      price: 25000,
      currency: "UAH",
      ageSeconds: 120,
    });
    // Без `filterId` — джерелом стає стеження за оголошенням.
    await seedNotification({
      userId: account.id,
      title: "Стежу сам: Canon EOS R6 Mark II body",
      price: 62000,
      currency: "UAH",
      ageSeconds: 60,
    });

    await page.goto("/history");

    await expect(page.getByRole("link", { name: /Стежу сам/ })).toBeVisible();
    await expect(page.getByText("стеження за оголошенням")).toBeVisible();
    // Рядок фільтра лишається рівно таким, як був, — і тільки в події фільтра.
    await expect(page.getByText("фільтр «Смартфони»")).toBeVisible();
    await expect(page.getByText("фільтр «Стежу сам")).toBeHidden();

    await page.screenshot({ path: "screenshots/nw556-history-sources.png", fullPage: true });
  });

  test("вибірка за фільтром не показує подій стеження", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Тільки цей фільтр");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Рядок фільтра",
      price: 100,
      currency: "UAH",
    });
    await seedNotification({ userId: account.id, title: "Рядок стеження", price: 200 });

    await page.goto(`/history?filter_id=${filter.id}`);

    await expect(page.getByRole("link", { name: "Рядок фільтра" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Рядок стеження" })).toBeHidden();
  });
});

test.describe("Історія: типи подій стеження", () => {
  /**
   * Чотири події стеження мають бути підписані тим, що сталося насправді.
   *
   * До цього значок був один на все, що не `price_drop`, — «Знайдено нове», —
   * тобто історія брехала про кожну з чотирьох: «оголошення знято» виглядало
   * як знахідка. Тест сіє всі чотири одразу саме тому, що головне тут — вони
   * **різні** між собою, а не кожен окремо.
   */
  test("кожна подія підписана тим, що сталося", async ({ signedIn: page, account }) => {
    await seedNotification({
      userId: account.id,
      title: "Стеження: ціна впала — Canon EOS R6",
      price: 27800,
      currency: "UAH",
      type: "price_change",
      eventKey: "29500.00→27800.00 UAH",
      ageSeconds: 40,
    });
    await seedNotification({
      userId: account.id,
      title: "Стеження: ціна зросла — Sony A7 IV",
      price: 29500,
      currency: "UAH",
      type: "price_change",
      eventKey: "27800.00→29500.00 UAH",
      ageSeconds: 30,
    });
    await seedNotification({
      userId: account.id,
      title: "Стеження: опис змінено — Nikon Z6 II",
      price: 41000,
      currency: "UAH",
      type: "content_change",
      eventKey: "a1b2c3d4e5f6",
      ageSeconds: 20,
    });
    await seedNotification({
      userId: account.id,
      title: "Стеження: оголошення знято — Fujifilm X-T5",
      price: 52000,
      currency: "UAH",
      type: "listing_removed",
      eventKey: "2026-08-13T18:00:00+00:00",
      status: "removed",
      ageSeconds: 10,
    });
    await seedNotification({
      userId: account.id,
      title: "Стеження: оголошення повернулося — Leica Q3",
      price: 210000,
      currency: "UAH",
      type: "listing_restored",
      eventKey: "2026-08-13T18:00:00+00:00",
      ageSeconds: 5,
    });

    await page.goto("/history");

    await expect(page.getByText("Оголошення знято", { exact: true })).toBeVisible();
    await expect(page.getByText("Оголошення повернулося", { exact: true })).toBeVisible();
    await expect(page.getByText("Ціна зросла", { exact: true })).toBeVisible();
    // 🔴 Те, чого людина не знає сама, — і через що пише в підтримку.
    await expect(page.getByText(/Перевірятимемо ще 14 днів/)).toBeVisible();
    // І найголовніше: жодна з подій стеження більше не «Знайдено нове».
    await expect(page.getByText("Знайдено нове")).toBeHidden();

    await page.screenshot({ path: "screenshots/nw559-history-event-types.png", fullPage: true });
  });

  test("за новим типом події можна відфільтрувати", async ({ signedIn: page, account }) => {
    await seedNotification({
      userId: account.id,
      title: "Знято: Fujifilm X-T5",
      price: 52000,
      currency: "UAH",
      type: "listing_removed",
      eventKey: "2026-08-13T18:00:00+00:00",
      status: "removed",
      ageSeconds: 20,
    });
    await seedNotification({
      userId: account.id,
      title: "Опис змінено: Nikon Z6 II",
      price: 41000,
      currency: "UAH",
      type: "content_change",
      eventKey: "a1b2c3d4e5f6",
      ageSeconds: 10,
    });

    await page.goto("/history");
    await page.getByRole("link", { name: "Знято", exact: true }).click();

    await expect(page.getByRole("link", { name: /Знято: Fujifilm/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /Опис змінено: Nikon/ })).toBeHidden();
  });
});

/**
 * Список — рядок на **оголошення**, а не на подію.
 *
 * Три падіння ціни в одному оголошенні — це одна картка з останнім падінням,
 * а не три картки поспіль. Головне, що тут перевіряється, — картка **каже**,
 * що подій більше: без цього рядка згортання виглядало б утратою сповіщень,
 * і клікати ніхто б не пішов.
 */
test.describe("Історія: рядок на оголошення", () => {
  test("кілька подій одного оголошення — одна картка з лічильником", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Згортання дублів");
    const first = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Тричі дешевшав: Canon EOS R6",
      price: 29500,
      currency: "UAH",
      ageSeconds: 300,
    });
    // Дві наступні події — на тому самому оголошенні.
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      listingId: first.listingId,
      title: "Тричі дешевшав: Canon EOS R6",
      type: "price_drop",
      eventKey: "29500.00→28000.00 UAH",
      ageSeconds: 200,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      listingId: first.listingId,
      title: "Тричі дешевшав: Canon EOS R6",
      type: "price_drop",
      eventKey: "28000.00→26000.00 UAH",
      ageSeconds: 100,
    });
    // Сусіднє оголошення з єдиною подією — щоб було видно, що лічильник
    // з'являється не в кожного рядка.
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Одна подія: Nikon Z6 II",
      price: 41000,
      currency: "UAH",
      ageSeconds: 50,
    });

    await page.goto("/history");

    const items = page.getByRole("listitem").filter({ has: page.getByRole("heading") });
    // Три події плюс одна — але карток дві, бо рядок на оголошення.
    await expect(items).toHaveCount(2);
    await expect(page.getByRole("link", { name: /ще 2 зміни/ })).toBeVisible();
    // В оголошення з єдиною подією згортати нема чого — лічильника немає…
    const single = items.filter({ has: page.getByRole("link", { name: /Одна подія/ }) });
    await expect(single.getByText(/показати всю історію/)).toBeHidden();
    // …але вхід на сторінку оголошення лишається: там звіт про авто, і подія,
    // що сталася рівно раз, не має бути від нього відрізана.
    await expect(
      single.getByRole("link", { name: /Що ми знаємо про це оголошення/ }),
    ).toBeVisible();

    await page.screenshot({ path: "screenshots/nw723-history-grouped.png", fullPage: true });
  });

  test("клік з рядка відкриває повну історію оголошення", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Перехід у деталі");
    const first = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Знайдено, подешевшало, зняли — Sony A7 IV",
      price: 62000,
      currency: "UAH",
      ageSeconds: 300,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      listingId: first.listingId,
      title: "Знайдено, подешевшало, зняли — Sony A7 IV",
      type: "price_drop",
      eventKey: "62000.00→58000.00 UAH",
      ageSeconds: 200,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      listingId: first.listingId,
      title: "Знайдено, подешевшало, зняли — Sony A7 IV",
      type: "listing_removed",
      eventKey: "2026-08-13T18:00:00+00:00",
      ageSeconds: 100,
    });

    await page.goto("/history");
    // Дослівна вимога критерію: повна історія **відкривається з інтерфейсу**,
    // а не тільки за прямою адресою.
    await page.getByRole("link", { name: /показати всю історію/ }).click();

    await expect(page).toHaveURL(new RegExp(`/history/${first.listingId}$`));
    await expect(
      page.getByRole("heading", { name: /Знайдено, подешевшало, зняли/, level: 1 }),
    ).toBeVisible();
    // Усі три події — на місці, кожна окремим рядком.
    const events = page.getByRole("listitem").filter({ has: page.getByRole("paragraph") });
    await expect(events).toHaveCount(3);
    await expect(page.getByText("3 події — найновіші згори.")).toBeVisible();

    await expect(page.getByRole("link", { name: "До історії" })).toBeVisible();
    await page.getByRole("link", { name: "До історії" }).click();
    await expect(page).toHaveURL(/\/history$/);
  });
});

/**
 * Врізка про строк зберігання — обов'язкова частина сторінки.
 *
 * 🔴 Числа тут пиняться **дослівно**: це та сама обіцянка, що в `README`
 * («Життєвий цикл оголошення») і `docs/promises.md` 1.6, і розійтися вони не
 * мають права. Якщо строк колись зміниться, цей тест має впасти — і змусити
 * поправити всі три тексти разом, а не лишити сервіс, який суперечить власній
 * документації.
 */
test.describe("Історія оголошення: строк зберігання", () => {
  test("сторінка каже, що історія обмежена строком", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Строк зберігання");
    const seeded = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Зняте оголошення — Fujifilm X-T5",
      price: 52000,
      currency: "UAH",
      status: "removed",
      type: "listing_removed",
      eventKey: "2026-08-13T18:00:00+00:00",
    });

    await page.goto(`/history/${seeded.listingId}`);

    // Сам строк — на екрані: без цього твердження «вся історія оголошення»
    // читалася б як «назавжди».
    const notice = page.getByRole("region", { name: "Скільки зберігається ця історія" });
    await expect(notice.getByText(/приблизно 3 з половиною місяці/)).toBeVisible();

    // Кроки — під підказкою. Числа пиняться так само дослівно, просто після
    // того, як підказку відкрили: врізка на чверть екрана заради них не варта
    // місця на сторінці, куди приходять дивитися ціни.
    await expect(page.getByText(/Через 14 днів/)).toBeHidden();
    await notice.getByRole("button", { name: "Як саме зникає історія оголошення" }).click();
    await expect(page.getByText(/Через 14 днів/)).toBeVisible();
    await expect(page.getByText(/Ще через 90 днів/)).toBeVisible();

    await page.screenshot({ path: "screenshots/nw723-listing-history.png", fullPage: true });
  });

  test("чуже оголошення — 404, а не чужа історія", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Свій фільтр");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Своє оголошення",
      price: 100,
      currency: "UAH",
    });

    // Id, якого в цього користувача точно немає: чуже й неіснуюче
    // оголошення сервіс не розрізняє навмисно.
    await page.goto("/history/999999999");

    // Перевіряється **сторінка**, а не код відповіді: `notFound()` у Next
    // віддає 404 лише у зібраному застосунку, а dev-сервер (на якому й
    // крутиться e2e-стек) на ту саму розмітку відповідає 200. Пиняти тут код
    // означало б пиняти режим запуску, а не поведінку.
    await expect(page.getByRole("heading", { name: "Сторінку не знайдено" })).toBeVisible();
    await expect(page.getByText(/Своє оголошення/)).toBeHidden();
  });
});

/**
 * `archived` — окремий стан, а не «просто знято».
 *
 * До цього він мовчки падав у `default` і підписувався як «Активне»: типи
 * такого не ловлять, бо обидва `switch` мали `default`. Тест пиняє підпис.
 */
test.describe("Історія: архівне оголошення", () => {
  test("архівне відрізняється від просто знятого", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Архів і зняте");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Щойно прибрали — Leica Q3",
      price: 210000,
      currency: "UAH",
      status: "removed",
      ageSeconds: 60,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Знято давно — Hasselblad X2D",
      price: 350000,
      currency: "UAH",
      status: "archived",
      ageSeconds: 30,
    });

    await page.goto("/history");

    const items = page.getByRole("listitem").filter({ has: page.getByRole("heading") });
    const archived = items.filter({ has: page.getByRole("link", { name: /Hasselblad/ }) });
    const removed = items.filter({ has: page.getByRole("link", { name: /Leica/ }) });
    await expect(archived.getByText("В архіві")).toBeVisible();
    await expect(removed.getByText("Видалено")).toBeVisible();
    // 🔴 Головне: архівне більше не читається як живе.
    await expect(archived.getByText("Активне")).toBeHidden();

    // І за ним можна відфільтрувати — чипс теж новий. Шукається саме в навігації
    // чипсів: рівно той самий текст носить значок у картці, і пошук по
    // документу знайшов би два елементи (те саме, що з «Ціна змінилася
    // відтоді» вище).
    await page
      .getByRole("navigation", { name: "Зрізи історії" })
      .getByRole("link", { name: "В архіві", exact: true })
      .click();
    await expect(page).toHaveURL(/listing_status=archived/);
    await expect(page.getByRole("link", { name: /Hasselblad/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /Leica/ })).toBeHidden();
  });
});

test.describe("Історія: версії оголошення", () => {
  test("рядок показує назву й опис тієї події, а не сьогоднішні", async ({
    signedIn: page,
    account,
  }) => {
    /**
     * 🔴 Це те, чим розділ був зламаний. Рядок брав заголовок і опис із
     * `listings`, тобто з поточного стану оголошення, — і подія тижневої
     * давнини показувала сьогоднішню назву. Тепер вона показує свою: ту, що
     * була в оголошенні на момент події, плюс попередню закресленою.
     */
    const filter = await createFilter(account, "Версії");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Sony A7 IV — ціну знижено, терміново",
      description: "Камера Sony A7 IV. Пробіг 8 тисяч. Торг при огляді.",
      price: 78000,
      currency: "UAH",
      titleAtNotification: "Sony A7 IV",
      descriptionAtNotification: "Камера Sony A7 IV. Пробіг 8 тисяч. Торг при огляді.",
      previousVersion: {
        title: "Сонька а7",
        description: "Камера Sony A7 IV. Пробіг 8 тисяч.",
      },
    });

    await page.goto("/history");

    // Назва події — та, що була тоді; сьогоднішньої в рядку немає взагалі.
    await expect(page.getByRole("link", { name: "Sony A7 IV", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: /терміново/ })).toBeHidden();
    // Попередня назва — поруч, закресленою.
    await expect(page.getByText("Сонька а7")).toBeVisible();
    await expect(page.getByText("Назву змінено")).toBeVisible();
    // І опис до правки, якого в історії не було зовсім.
    await expect(
      page.getByText("Камера Sony A7 IV. Пробіг 8 тисяч.", { exact: true }),
    ).toBeVisible();
  });

  test("кожна подія оголошення несе свою пару «до → після»", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Дві зміни");
    const first = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Nikon Z6 III",
      price: 90000,
      currency: "UAH",
      ageSeconds: 7200,
      titleAtNotification: "Nikon Z6",
      previousVersion: { title: "Нікон з6" },
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      listingId: first.listingId,
      title: "Nikon Z6 III",
      ageSeconds: 60,
      type: "content_change",
      eventKey: "b2c3d4e5f6a1",
      titleAtNotification: "Nikon Z6 III",
      previousVersion: { title: "Nikon Z6" },
    });

    await page.goto(`/history/${first.listingId}`);

    const rows = page.getByRole("listitem").filter({ has: page.getByRole("heading") });
    // Найновіша згори: «Nikon Z6» → «Nikon Z6 III».
    await expect(rows.nth(0).getByRole("link", { name: "Nikon Z6 III" })).toBeVisible();
    await expect(rows.nth(0).getByText("Nikon Z6", { exact: true })).toBeVisible();
    // А старіша — «Нікон з6» → «Nikon Z6»: інша пара, а не та сама двічі.
    await expect(rows.nth(1).getByRole("link", { name: "Nikon Z6", exact: true })).toBeVisible();
    await expect(rows.nth(1).getByText("Нікон з6")).toBeVisible();
  });
});

/**
 * Вкладки по типу оголошення — друга вісь над чипсами.
 *
 * 🔴 Головне тут — **авто сіються під маркою** (973 — BMW, 1037 — Kia), як їх
 * і кладе OLX. Оголошення з `category_id = 108` у живій базі не буває майже
 * ніколи, тож тест, який сіяв би 108, був би зелений і при реалізації, що
 * порівнює категорію з коренем гілки замість усієї гілки.
 */
test.describe("Історія: вкладки по типу оголошення", () => {
  /** Три оголошення різних типів під одним фільтром. */
  async function seedThreeTypes(account: { id: number }, filterId: number) {
    await seedNotification({
      userId: account.id,
      filterId,
      title: "BMW 320d 2019",
      price: 20000,
      currency: "USD",
      categoryId: 973,
      ageSeconds: 180,
    });
    await seedNotification({
      userId: account.id,
      filterId,
      title: "2к квартира на Подолі",
      price: 85000,
      currency: "USD",
      categoryId: 1758,
      ageSeconds: 120,
    });
    await seedNotification({
      userId: account.id,
      filterId,
      title: "Монітор Dell U2723QE",
      price: 12000,
      currency: "UAH",
      categoryId: 83,
      ageSeconds: 60,
    });
  }

  test("вкладка «Авто» збирає оголошення, що лежать під маркою", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Усе підряд");
    await seedThreeTypes(account, filter.id);

    await page.goto("/history");
    const tabs = page.getByRole("navigation", { name: "Типи оголошень" });
    await expect(tabs.getByRole("link", { name: "Усі" })).toBeVisible();

    await tabs.getByRole("link", { name: "Авто" }).click();

    await expect(page).toHaveURL(/listing_type=car/);
    await expect(page.getByRole("link", { name: "BMW 320d 2019" })).toBeVisible();
    await expect(page.getByRole("link", { name: "2к квартира на Подолі" })).toBeHidden();
    await expect(page.getByRole("link", { name: "Монітор Dell U2723QE" })).toBeHidden();
  });

  test("«Квартири» беруть і продаж, і оренду", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Нерухомість");
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Продам 1к квартиру",
      price: 50000,
      currency: "USD",
      categoryId: 1758,
      ageSeconds: 120,
    });
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Оренда 2к квартири",
      price: 18000,
      currency: "UAH",
      // Довгострокова оренда — інша підгілка 1757, ніж продаж.
      categoryId: 1760,
      ageSeconds: 60,
    });

    await page.goto("/history?listing_type=apartment");

    await expect(page.getByRole("link", { name: "Продам 1к квартиру" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Оренда 2к квартири" })).toBeVisible();
  });

  test("«Інше» лишає те, що не авто й не квартира", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Решта");
    await seedThreeTypes(account, filter.id);

    await page.goto("/history?listing_type=other");

    await expect(page.getByRole("link", { name: "Монітор Dell U2723QE" })).toBeVisible();
    await expect(page.getByRole("link", { name: "BMW 320d 2019" })).toBeHidden();
    await expect(page.getByRole("link", { name: "2к квартира на Подолі" })).toBeHidden();
  });

  test("🔴 вкладка й чипс поєднуються, а не скидають одне одного", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Дві осі");
    // Авто, яке подешевшало, — має лишитися під обома звуженнями.
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Kia Ceed 2020",
      price: 14000,
      currency: "USD",
      categoryId: 1037,
      type: "price_drop",
      eventKey: "kia:drop",
      ageSeconds: 120,
    });
    // Авто без падіння ціни — його має відсіяти чипс.
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "BMW X5 2018",
      price: 30000,
      currency: "USD",
      categoryId: 973,
      ageSeconds: 90,
    });
    // Квартира, що подешевшала, — її має відсіяти вкладка.
    await seedNotification({
      userId: account.id,
      filterId: filter.id,
      title: "Квартира зі знижкою",
      price: 70000,
      currency: "USD",
      categoryId: 1758,
      type: "price_drop",
      eventKey: "flat:drop",
      ageSeconds: 60,
    });

    await page.goto("/history?listing_type=car");
    // Клік по чипсу не має збити вкладку: інакше звузити авто до подешевшалих
    // неможливо, і саме це ламалося б мовчки.
    await page
      .getByRole("navigation", { name: "Зрізи історії" })
      .getByRole("link", {
        name: "Ціна впала",
      })
      .click();

    await expect(page).toHaveURL(/listing_type=car/);
    await expect(page).toHaveURL(/type=price_drop/);
    await expect(page.getByRole("link", { name: "Kia Ceed 2020" })).toBeVisible();
    await expect(page.getByRole("link", { name: "BMW X5 2018" })).toBeHidden();
    await expect(page.getByRole("link", { name: "Квартира зі знижкою" })).toBeHidden();
  });

  test("сміття в параметрі дає повну історію, а не помилку", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Сміття в URL");
    await seedThreeTypes(account, filter.id);

    await page.goto("/history?listing_type=%3B+drop+table");

    await expect(page.getByRole("link", { name: "BMW 320d 2019" })).toBeVisible();
    await expect(page.getByRole("link", { name: "2к квартира на Подолі" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Монітор Dell U2723QE" })).toBeVisible();
  });
});
