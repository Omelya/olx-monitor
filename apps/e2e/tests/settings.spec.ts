import { createAccount, PASSWORD } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { goToSection } from "../src/ui";

/**
 * Сторінка налаштувань і зміна пароля.
 *
 * Головне, що тут перевіряється, — не сама форма, а її наслідок: після зміни
 * пароля старий більше не пускає, а новий пускає. Саме тому тест доходить до
 * виходу й повторного входу, а не обмежується повідомленням про успіх.
 */

const NEW_PASSWORD = "e2e-staple-thunder-marble";

test.describe("Налаштування акаунта", () => {
  test("показує пошту акаунта й форму зміни пароля", async ({ signedIn: page, account }) => {
    await page.goto("/settings");

    await expect(page.getByRole("heading", { name: "Налаштування", exact: true })).toBeVisible();
    // Пошта read-only — просто текстом, без інпута. Шукаємо її саме в картці
    // «Обліковий запис»: на сторінці та сама адреса є ще й у секції
    // підтвердження пошти, а від `md` — ще й у шапці (`site-header.tsx`).
    // `.first()` по всій сторінці мовчки ловив би будь-яке з цих місць.
    await expect(
      page.getByRole("region", { name: "Обліковий запис" }).getByText(account.email),
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "Пароль", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Змінити пароль" })).toBeVisible();
  });

  test("у навігації є посилання на налаштування", async ({ signedIn: page }) => {
    await page.goto("/filters");

    // Через помічник, а не `getByRole` на місці: розділ живе в sidebar або в
    // drawer залежно від ширини вікна, і на вузькому viewport панель спершу
    // треба відкрити. Без цього тест клікав би по посиланню, якого ще немає
    // в DOM.
    await goToSection(page, "Налаштування");

    await expect(page).toHaveURL(/\/settings$/);
  });

  test("зміна пароля: старий більше не пускає, новий пускає", async ({ page }) => {
    // Свій акаунт, а не фікстура `signedIn`: тест міняє йому пароль, і
    // ділити такого користувача з іншим тестом не можна.
    const account = await createAccount("settings-change");

    await page.goto("/login");
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    await page.goto("/settings");
    await page.getByLabel("Поточний пароль").fill(account.password);
    await page.getByLabel("Новий пароль", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Повторіть новий пароль").fill(NEW_PASSWORD);
    await page.getByRole("button", { name: "Змінити пароль" }).click();

    // Людині сказано словами, що інші пристрої розлогінено.
    await expect(page.getByText(/Усі інші пристрої розлогінено/)).toBeVisible();
    // Власна сесія жива: нас не викинуло на форму входу.
    await expect(page).toHaveURL(/\/settings$/);

    // Сесія справді робоча — переходимо в інший розділ без повторного входу.
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    await page.getByRole("button", { name: "Вийти" }).click();
    await expect(page).toHaveURL(/\/login/);

    // Старий пароль мертвий.
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page.getByText("Невірний email або пароль")).toBeVisible();
    await expect(page).toHaveURL(/\/login/);

    // А новий — працює.
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(NEW_PASSWORD);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/filters$/);
  });

  test("невірний поточний пароль показує помилку під полем", async ({ signedIn: page }) => {
    await page.goto("/settings");

    await page.getByLabel("Поточний пароль").fill("definitely-not-the-password");
    await page.getByLabel("Новий пароль", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Повторіть новий пароль").fill(NEW_PASSWORD);
    await page.getByRole("button", { name: "Змінити пароль" }).click();

    await expect(page.getByText("Поточний пароль невірний")).toBeVisible();
    // Пароль не змінився — про успіх не сказано нічого.
    await expect(page.getByText(/Усі інші пристрої розлогінено/)).toBeHidden();
  });

  test("закороткий новий пароль форма не відправляє", async ({ signedIn: page }) => {
    await page.goto("/settings");

    await page.getByLabel("Поточний пароль").fill(PASSWORD);
    await page.getByLabel("Новий пароль", { exact: true }).fill("short");
    await page.getByLabel("Повторіть новий пароль").fill("short");
    await page.getByRole("button", { name: "Змінити пароль" }).click();

    await expect(page.getByText(/не коротшим за 8 символів/i)).toBeVisible();
  });

  test("розбіжні підтвердження форма не відправляє", async ({ signedIn: page }) => {
    await page.goto("/settings");

    await page.getByLabel("Поточний пароль").fill(PASSWORD);
    await page.getByLabel("Новий пароль", { exact: true }).fill(NEW_PASSWORD);
    await page.getByLabel("Повторіть новий пароль").fill(`${NEW_PASSWORD}-typo`);
    await page.getByRole("button", { name: "Змінити пароль" }).click();

    await expect(page.getByText("Паролі не збігаються")).toBeVisible();
  });

  test("гостя зі /settings відправляє на /login", async ({ page }) => {
    await page.goto("/settings");

    await expect(page).toHaveURL(/\/login\?next=%2Fsettings/);
  });
});
