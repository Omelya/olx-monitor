import { expect, test } from "../src/fixtures";

/**
 * Сторінка «Сповіщення»: порожній стан і видача коду прив'язки.
 *
 * ⚠️ Прив'язку **до кінця** довести неможливо: другу половину робить справжній
 * Telegram — користувач відкриває deep link, бот отримує `/start <token>`. У
 * тестовому стеку токена бота немає (`TELEGRAM_BOT_TOKEN` порожній — штатний
 * стан, див. README), тому перевіряється рівно те, що належить фронтенду:
 * порожній стан, видача коду й запасний шлях «надішліть боту /start <код>»,
 * який показується саме тоді, коли @username бота серверу невідомий.
 */

test.describe("Канали сповіщень", () => {
  test("порожній стан пояснює, чому сервіс мовчить", async ({ signedIn: page }) => {
    await page.goto("/channels");

    await expect(page.getByRole("heading", { name: "Сповіщення", exact: true })).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Сповіщення ще нікуди не йдуть" }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Підключити Telegram" })).toBeVisible();
  });

  test("кнопка видає одноразовий код прив'язки", async ({ signedIn: page }) => {
    await page.goto("/channels");

    await page.getByRole("button", { name: "Підключити Telegram" }).click();

    // Без @username бота фронтенд показує чесний ручний шлях замість посилання.
    const command = page.getByText(/^\/start\s\S+/);
    await expect(command).toBeVisible();
    await expect(page.getByRole("button", { name: "Скопіювати команду" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Оновити стан" })).toBeVisible();

    const token = (await command.innerText()).replace("/start", "").trim();
    expect(token.length).toBeGreaterThan(10);
  });

  test("форма пошти підставляє адресу акаунта, але дає ввести іншу", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/channels");

    // Адреса, якою людина увійшла, — найімовірніша відповідь на «куди слати»,
    // тож форма пропонує саме її, і каже про це словами.
    const field = page.getByLabel("Адреса для сповіщень");
    await expect(field).toHaveValue(account.email);
    await expect(page.getByText("Підставили пошту вашого акаунта")).toBeVisible();
    await page.screenshot({ path: "screenshots/channels-email-prefilled.png", fullPage: true });

    // Вихід із підстановки має бути явним: інша адреса — порожнє поле.
    await page.getByRole("button", { name: "Ввести іншу адресу" }).click();
    await expect(field).toHaveValue("");
    await page.screenshot({ path: "screenshots/channels-email-custom.png", fullPage: true });

    // І назад: передумав — повертає пошту акаунта, не набираючи її руками.
    await page.getByRole("button", { name: "Використати пошту акаунта" }).click();
    await expect(field).toHaveValue(account.email);
  });

  test("код видається новий на кожне натискання", async ({ signedIn: page }) => {
    await page.goto("/channels");
    await page.getByRole("button", { name: "Підключити Telegram" }).click();
    const first = (await page.getByText(/^\/start\s\S+/).innerText()).trim();

    // Живий код у користувача завжди один: попередній гасне. Тому й перевіряємо
    // з нової сторінки, а не повторним натисканням тієї самої кнопки.
    await page.reload();
    await page.getByRole("button", { name: "Підключити Telegram" }).click();
    const second = (await page.getByText(/^\/start\s\S+/).innerText()).trim();

    expect(second).not.toBe(first);
  });
});
