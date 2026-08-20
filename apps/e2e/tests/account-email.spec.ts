import { createAccount, createFilter, listFilters, PASSWORD } from "../src/backend";
import { db, verificationToken } from "../src/db";
import { expect, signIn, test } from "../src/fixtures";

/**
 * Підтвердження пошти акаунта й гейт на створення.
 *
 * ⚠️ **Це єдиний спек, який іде справжнім шляхом підтвердження**: решта
 * отримує вже підтверджених користувачів фікстурою (`createAccount`), інакше
 * кожен перевіряв би гейт замість своєї теми. Тому саме тут не можна зрізати
 * кути: код беремо той самий, що поїхав у листі, сторінку відкриваємо ту саму,
 * що в посиланні, і в кінці перевіряємо не напис, а створений фільтр.
 *
 * Код читається з бази, а не з Mailpit, свідомо: перевіряється шлях
 * підтвердження, а не доставка пошти, і залежність від поштового сервера
 * зробила б спек крихким там, де він нічого не доводить.
 */

test.describe("Підтвердження пошти акаунта", () => {
  test("шлях від листа до знятого гейта", async ({ page, context }) => {
    const account = await createAccount("verify-flow", { verified: false });
    await signIn(page, account.email, PASSWORD);

    // 1. У налаштуваннях видно стан і кнопку.
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Підтвердження пошти" })).toBeVisible();
    await expect(page.getByText(/ще не підтверджено/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw547-settings-unverified.png", fullPage: true });

    // 2. Створити фільтр поки не можна, і сторінка каже про це словами.
    await page.goto("/filters");
    await expect(page.getByText(/Щоб створювати фільтри/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw547-filters-gated.png", fullPage: true });
    await page.goto("/filters/new");
    await expect(page.getByRole("link", { name: "Підтвердити пошту" })).toBeVisible();
    // Форми немає взагалі — до полів, які впруться в 403, людину не ведуть.
    await expect(page.getByLabel("Назва фільтра")).toBeHidden();

    // 3. Посилання з листа. Сторінка публічна, тож відкриваємо її в чистому
    //    контексті, без сесії, — саме так це відбувається з телефона.
    const token = await verificationToken(account.email);
    const guest = await context.browser()!.newContext();
    const guestPage = await guest.newPage();
    await guestPage.goto(`/email/verify?token=${encodeURIComponent(token)}`);
    await expect(
      guestPage.getByRole("heading", { name: "Підтвердьте пошту акаунта" }),
    ).toBeVisible();
    await guestPage.screenshot({ path: "screenshots/nw547-verify-page.png", fullPage: true });
    await guestPage.getByRole("button", { name: "Підтвердити пошту" }).click();
    await expect(guestPage.getByText(new RegExp(`${account.email} підтверджено`))).toBeVisible();
    await guestPage.screenshot({ path: "screenshots/nw547-verify-done.png", fullPage: true });
    await guest.close();

    // 4. Гейта більше немає — і це перевіряється створенням, а не написом.
    await page.goto("/filters/new");
    await page.getByLabel("Назва фільтра").fill("Після підтвердження");
    await page.getByLabel("Пошуковий запит").fill("велосипед");
    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);
    await expect(
      page.getByRole("link", { name: "Після підтвердження", exact: true }),
    ).toBeVisible();

    // 5. Налаштування показують підтверджений стан.
    await page.goto("/settings");
    await expect(page.getByText(/Пошту підтверджено/)).toBeVisible();
    await page.screenshot({ path: "screenshots/nw547-settings-verified.png", fullPage: true });
  });

  test("непідтверджений бачить врізку на сповіщеннях замість форм", async ({ page }) => {
    const account = await createAccount("verify-channels", { verified: false });
    await signIn(page, account.email, PASSWORD);

    await page.goto("/channels");

    await expect(page.getByText(/Щоб підключати канали/)).toBeVisible();
    await expect(page.getByRole("link", { name: "Підтвердити пошту" })).toBeVisible();
    // Форм підключення немає: усе, що вони зробили б, — 403.
    await expect(page.getByRole("button", { name: "Підключити Telegram" })).toBeHidden();
    await expect(page.getByLabel("Адреса для сповіщень")).toBeHidden();
    // Кнопку push тут не перевіряємо: у тестовому стеку її немає в принципі —
    // ні VAPID-ключів, ні secure context на `http://web:3000`. Її неактивний
    // стан під гейтом лишається на совісті `PushChannel` (проп `canConnect`).
    await page.screenshot({ path: "screenshots/nw547-channels-gated.png", fullPage: true });
  });

  test("непідтверджений усе одно керує тим, що вже має", async ({ page }) => {
    // Фільтр створює підтверджений користувач, а далі підтвердження знімаємо
    // прямо в базі: так виглядає той, хто зареєструвався до появи гейта.
    const account = await createAccount("verify-cleanup");
    const filter = await createFilter(account, "Наявний фільтр", { query: "самокат" });
    await db().query("UPDATE users SET email_verified_at = NULL WHERE id = $1", [account.id]);
    await signIn(page, account.email, PASSWORD);

    await page.goto("/filters");

    // Фільтр на місці й керується — гейт про створення нового, а не про
    // зупинку наявного.
    await expect(page.getByRole("link", { name: filter.name, exact: true })).toBeVisible();
    await page.getByRole("switch", { name: `Вимкнути фільтр «${filter.name}»` }).click();
    await expect(
      page.getByRole("switch", { name: `Увімкнути фільтр «${filter.name}»` }),
    ).not.toBeChecked();

    // І видалити його теж можна: прибрати за собою має бути можливо завжди.
    await page.getByRole("button", { name: `Видалити фільтр «${filter.name}»` }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Видалити" }).click();
    // Чекаємо саме на порожній стан, а не на зникнення посилання: поки діалог
    // відкритий, тло під ним `aria-hidden`, тож посилання «зникає» ще до того,
    // як запит дійшов до бекенда, — і наступна перевірка в базі стріляла б у
    // порожнечу.
    await expect(page.getByRole("heading", { name: "Поки що жодного фільтра" })).toBeVisible();
    expect(await listFilters(account)).toHaveLength(0);
  });

  test("підтверджена пошта акаунта підключається без листа", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/channels");

    // Адреса акаунта підставлена, і форма чесно обіцяє підключення без листа.
    await expect(page.getByLabel("Адреса для сповіщень")).toHaveValue(account.email);
    await expect(page.getByText(/Вона вже підтверджена, тому листа не буде/)).toBeVisible();

    await page.getByRole("button", { name: "Підключити пошту" }).click();

    // Канал з'явився одразу — без «перевірте пошту» й без переходу за посиланням.
    // Без `exact`: у заголовку картки поруч із назвою стоїть значок стану.
    await expect(page.getByRole("heading", { name: /^Пошта/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Надіслати тестовий лист" })).toBeVisible();
    // Угору перед знімком: шапка липка, і зі середини сторінки вона перекриває
    // саме ту картку, заради якої знімок і робиться.
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: "screenshots/nw547-email-connected.png", fullPage: true });
  });
});
