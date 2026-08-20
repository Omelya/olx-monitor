import { createAccount, createFilter, PASSWORD } from "../src/backend";
import { db } from "../src/db";
import { expect, signIn, test } from "../src/fixtures";

/**
 * Видалення акаунта й повернення його входом.
 *
 * Головний спек іде повний шлях і закінчується **не написом, а даними**:
 * фільтр, створений до видалення, має бути на місці після відновлення. Інакше
 * тест доводив би тільки те, що кнопки натискаються.
 *
 * ⚠️ Про селектори: `getByRole("alert")` тут не використовується навмисно — він
 * завжди матчить порожній `__next-route-announcer__` від Next. Скрізь текст.
 *
 * Свій акаунт у кожному тесті обов'язковий (а не фікстура `signedIn`): тести
 * ідуть паралельно, і ділити з кимось користувача, якого зараз видалять, не
 * можна.
 */

test.describe("Видалення акаунта", () => {
  test("видалити → вхід пропонує відновити → відновити → фільтри на місці", async ({ page }) => {
    const account = await createAccount("delete-restore");
    const filter = await createFilter(account, "Фільтр до видалення", { query: "ровер" });
    await signIn(page, account.email, PASSWORD);

    // 1. Секція стоїть останньою на сторінці й пояснює строк.
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Видалення акаунта" })).toBeVisible();
    await expect(page.getByText(/14 днів/).first()).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-settings-danger.png", fullPage: true });

    // 2. Діалог каже і про відновлення, і про те, що буде потім.
    await page.getByRole("button", { name: "Видалити акаунт" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog.getByText(/Видалити обліковий запис\?/)).toBeVisible();
    await expect(dialog.getByText(/буде видалено назавжди/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-delete-dialog.png", fullPage: true });

    // 3. Без пароля не видаляє — його вимагає бекенд, і форма про це каже.
    await dialog.getByRole("button", { name: "Так, видалити" }).click();
    await expect(dialog.getByText("Введіть поточний пароль")).toBeVisible();

    // 4. З паролем — видаляє й викидає на вхід із поясненням.
    await dialog.getByLabel("Поточний пароль").fill(PASSWORD);
    await dialog.getByRole("button", { name: "Так, видалити" }).click();
    await expect(page).toHaveURL(/\/login\?reason=deleted/);
    await expect(page.getByText(/Обліковий запис видалено/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-login-deleted.png", fullPage: true });

    // 5. Кабінет замкнено: сесії більше немає.
    await page.goto("/filters");
    await expect(page).toHaveURL(/\/login/);

    // 6. Спроба входу пропонує повернути акаунт — спокійно й з датою.
    await page.goto("/login");
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(PASSWORD);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page.getByText(/Його ще можна відновити — до/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-login-restore-offer.png", fullPage: true });

    // 7. Відновлення повертає той самий кабінет — з тим самим фільтром.
    await page.getByRole("button", { name: "Відновити акаунт" }).click();
    await expect(page).toHaveURL(/\/filters$/);
    await expect(page.getByRole("link", { name: filter.name, exact: true })).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-restored-filters.png", fullPage: true });
  });

  test("невірний пароль до видаленого акаунта нічого не розповідає", async ({ page }) => {
    // 🔴 Та сама межа, що й у тестах API: код `account_deleted` не має
    // перетворювати форму входу на перевірку «чи існує такий акаунт».
    const account = await createAccount("delete-oracle");
    await db().query("UPDATE users SET deleted_at = now() WHERE id = $1", [account.id]);

    await page.goto("/login");
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill("definitely-not-the-password");
    await page.getByRole("button", { name: "Увійти" }).click();

    // Звичайна відмова — рівно та сама, що й на неіснуючу адресу.
    await expect(page.getByText("Невірний email або пароль")).toBeVisible();
    await expect(page.getByRole("button", { name: "Відновити акаунт" })).toBeHidden();
  });

  test("видалений акаунт не пускає за старою кукою", async ({ signedIn: page, account }) => {
    // Куки в браузері лишаються, а токени в них уже мертві: перевіряємо, що
    // застосунок від цього не показує напівпорожній кабінет.
    await db().query("UPDATE users SET deleted_at = now() WHERE id = $1", [account.id]);

    await page.goto("/settings");

    await expect(page).toHaveURL(/\/login/);
  });

  test("реєстрація на адресу видаленого акаунта веде відновлювати", async ({ page }) => {
    const account = await createAccount("delete-reregister");
    await db().query("UPDATE users SET deleted_at = now() WHERE id = $1", [account.id]);

    await page.goto("/register");
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Повторіть пароль").fill(PASSWORD);
    await page.getByRole("button", { name: "Створити акаунт" }).click();

    await expect(page.getByText(/належить видаленому обліковому запису/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw550-register-deleted.png", fullPage: true });
  });
});
