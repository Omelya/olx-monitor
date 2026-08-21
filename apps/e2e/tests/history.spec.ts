import { createFilter } from "../src/backend";
import { NO_CHANNEL_ERROR, seedNotification } from "../src/db";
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

    await page.getByRole("link", { name: "Ціна змінилася", exact: true }).click();
    await expect(page).toHaveURL(/changed=price/);
    await expect(page.getByRole("link", { name: "Подешевшало" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Уже зняли" })).toBeHidden();
    // Значок «Ціна змінилася» шукається **всередині картки**, а не на всій
    // сторінці: рівно той самий текст носить і активний чипс над списком, тож
    // пошук по документу знайшов би два елементи й упав на strict mode.
    const cheaper = items.filter({ has: page.getByRole("link", { name: "Подешевшало" }) });
    await expect(cheaper.getByText("Ціна змінилася")).toBeVisible();

    await page.getByRole("link", { name: "Усі", exact: true }).click();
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
    await expect(page.getByText(/Перевірятимемо ще 24 години/)).toBeVisible();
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
