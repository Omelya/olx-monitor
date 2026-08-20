import { createAccount, createFilter } from "../src/backend";
import { seedFilterListing, seedNotification } from "../src/db";
import { expect, test } from "../src/fixtures";

/**
 * Ізоляція користувачів очима браузера.
 *
 * Бекенд на чужий об'єкт відповідає **404, а не 403** — навмисно: 403
 * підтверджував би, що об'єкт існує, і перебором id можна було б вивчати чужі
 * дані. Тут перевіряється, що фронтенд цей контракт не псує: чужий фільтр за
 * прямим посиланням має виглядати рівно як неіснуючий.
 */

test.describe("Ізоляція користувачів", () => {
  test("чужий фільтр за прямим URL — сторінка «не знайдено»", async ({ signedIn: page }) => {
    const stranger = await createAccount("stranger");
    const foreign = await createFilter(stranger, "Чужий фільтр", { query: "секрет" });

    await page.goto(`/filters/${foreign.id}`);

    await expect(page.getByRole("heading", { name: "Сторінку не знайдено" })).toBeVisible();
    // Назва чужого фільтра не має просочитися навіть у заголовок вкладки.
    await expect(page.getByText("Чужий фільтр")).toBeHidden();
    await expect(page.getByRole("link", { name: "До списку фільтрів" })).toBeVisible();
  });

  test("чужа стрічка оголошень за прямим URL — теж «не знайдено»", async ({ signedIn: page }) => {
    const stranger = await createAccount("stranger");
    const foreign = await createFilter(stranger, "Чужий фільтр", { query: "секрет" });
    await seedFilterListing({
      filterId: foreign.id,
      title: "Чуже оголошення у стрічці",
      price: 999,
      currency: "UAH",
    });

    await page.goto(`/filters/${foreign.id}/listings`);

    // Саме «не знайдено», а не екран помилки: бекенд на чужий фільтр віддає
    // 404, і стрічка має виглядати рівно як неіснуюча сторінка.
    await expect(page.getByRole("heading", { name: "Сторінку не знайдено" })).toBeVisible();
    await expect(page.getByText("Чуже оголошення у стрічці")).toBeHidden();
    await expect(page.getByText("Чужий фільтр")).toBeHidden();
  });

  test("неіснуючий фільтр виглядає так само", async ({ signedIn: page }) => {
    await page.goto("/filters/999999999");

    await expect(page.getByRole("heading", { name: "Сторінку не знайдено" })).toBeVisible();

    await page.goto("/filters/999999999/listings");

    await expect(page.getByRole("heading", { name: "Сторінку не знайдено" })).toBeVisible();
  });

  test("чужі сповіщення не потрапляють в історію", async ({ signedIn: page, account }) => {
    const stranger = await createAccount("stranger");
    const strangerFilter = await createFilter(stranger, "Чужий фільтр");
    await seedNotification({
      userId: stranger.id,
      filterId: strangerFilter.id,
      title: "Чуже оголошення",
      price: 12345,
      currency: "UAH",
    });

    const own = await createFilter(account, "Свій фільтр");
    await seedNotification({
      userId: account.id,
      filterId: own.id,
      title: "Своє оголошення",
      price: 500,
      currency: "UAH",
    });

    await page.goto("/history");

    await expect(page.getByRole("link", { name: "Своє оголошення" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Чуже оголошення" })).toBeHidden();
  });

  test("звуження історії за чужим filter_id не показує даних", async ({ signedIn: page }) => {
    const stranger = await createAccount("stranger");
    const foreign = await createFilter(stranger, "Чужий фільтр");
    await seedNotification({
      userId: stranger.id,
      filterId: foreign.id,
      title: "Чуже оголошення",
      price: 777,
      currency: "UAH",
    });

    await page.goto(`/history?filter_id=${foreign.id}`);

    // Бекенд віддає 404 (як і на неіснуючий id), фронтенд показує помилку
    // завантаження — головне, що жодного чужого рядка тут немає.
    await expect(page.getByText("Чуже оголошення")).toBeHidden();
    // Саме та панель помилки, а не будь-який `role="alert"`: Next тримає на
    // сторінці власний порожній анонсер маршрутів із тією ж роллю, тож голий
    // `getByRole("alert")` знаходив би два елементи й падав на strict mode.
    await expect(
      page.getByRole("alert").filter({ hasText: "Не вдалося завантажити історію" }),
    ).toBeVisible();
  });
});
