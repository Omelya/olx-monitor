import { createAccount, PASSWORD, uniqueEmail } from "../src/backend";
import { expect, test } from "../src/fixtures";

/**
 * Вхід, вихід і воротар маршрутів.
 *
 * Це єдиний файл, де автентифікація робиться руками через форму: решта тестів
 * ставить сесію запитом (`src/fixtures.ts`), бо клікати по `/login` двадцять
 * разів поспіль означало б перевіряти одне й те саме.
 */

test.describe("Автентифікація", () => {
  test("гостя із захищеного маршруту відправляє на /login", async ({ page }) => {
    await page.goto("/filters");

    await expect(page).toHaveURL(/\/login\?next=%2Ffilters/);
    await expect(page.getByRole("button", { name: "Увійти" })).toBeVisible();
  });

  test("після входу повертає туди, куди користувач ішов", async ({ page }) => {
    const account = await createAccount();

    await page.goto("/history");
    await expect(page).toHaveURL(/\/login\?next=%2Fhistory/);

    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();

    await expect(page).toHaveURL(/\/history$/);
    await expect(page.getByRole("heading", { name: "Історія", exact: true })).toBeVisible();
  });

  test("реєстрація одразу вводить у застосунок", async ({ page }) => {
    const email = uniqueEmail("signup");

    await page.goto("/register");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Пароль", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Повторіть пароль").fill(PASSWORD);
    await page.getByRole("button", { name: "Створити акаунт" }).click();

    // Реєстрація логінить сама — тому список фільтрів, а не форма входу.
    await expect(page).toHaveURL(/\/filters$/);
    await expect(page.getByRole("heading", { name: "Поки що жодного фільтра" })).toBeVisible();

    // Сесія справді **своя**, а не «хоч чиясь»: у налаштуваннях лежить рівно
    // та адреса, якою щойно реєструвалися. Раніше цю ж думку перевіряли поштою
    // в шапці — але там її від `lg` немає (`site-header.tsx`), і тест про вхід
    // падав від верстки шапки, до якої йому діла немає.
    await page.goto("/settings");
    await expect(
      page.getByRole("region", { name: "Обліковий запис" }).getByText(email),
    ).toBeVisible();
  });

  test("вихід повертає до форми входу й закриває доступ", async ({ signedIn: page }) => {
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    await page.getByRole("button", { name: "Вийти" }).click();
    await expect(page).toHaveURL(/\/login/);

    // Куки стерті: захищений маршрут знову недоступний.
    await page.goto("/filters");
    await expect(page).toHaveURL(/\/login/);
  });

  test("невірний пароль лишає на сторінці й показує помилку", async ({ page }) => {
    const account = await createAccount();

    await page.goto("/login");
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill("definitely-not-the-password");
    await page.getByRole("button", { name: "Увійти" }).click();

    await expect(page.getByText("Невірний email або пароль")).toBeVisible();
    await expect(page).toHaveURL(/\/login/);
  });

  test("авторизованого не пускає назад на /login", async ({ signedIn: page }) => {
    await page.goto("/login");

    await expect(page).toHaveURL(/\/filters$/);
  });
});
