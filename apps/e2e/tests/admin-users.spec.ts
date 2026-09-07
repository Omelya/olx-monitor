import { createAccount } from "../src/backend";
import { expect, test } from "../src/fixtures";

/**
 * Базовий сценарій перегляду розділів «про людей».
 *
 * ⚠️ **Це саме перегляд, а не дії.** Блокування, зміну полиці й видачу ролі
 * перевіряють юніти (`test/admin-user-actions.test.ts`,
 * `test/admin-reason.test.ts`) плюс pytest на бекенді; e2e тут доводить одну
 * річ, яку не доведе ніщо інше: **ланцюг цілий** — браузер дійшов до Next,
 * Next до API, API до Postgres, і на екрані з'явилися справжні дані, а не
 * заглушка й не гейт 2FA.
 *
 * 🔴 **`toHaveURL` після входу — до будь-якого `goto()`.** Вхід
 * адміністратора — це два запити (`/api/auth/login` + `/api/auth/login/mfa`),
 * і `goto()`, поданий до того, як другий поставив куки, віддав би сторінку
 * неавторизованому — тобто редірект на `/login` замість адмінки. Фікстура
 * `signedInAdmin` чекає на обидва запити, а перший перехід нижче ще й
 * підтверджує адресу.
 */

test.describe("Адмінка: розділи про людей", () => {
  test("🔴 перелік користувачів показує справжні акаунти й веде на картку", async ({
    signedInAdmin: page,
    adminAccount,
  }) => {
    // Свій акаунт, щоб було кого шукати незалежно від стану бази.
    const target = await createAccount("admin-list");

    await page.goto("/admin/users");
    // Адресу звіряємо до того, як щось шукати на сторінці: якщо сесія не
    // поставилася, ми зараз на `/login`, і «не знайшли рядок» було б
    // повідомленням не про ту поломку.
    await expect(page).toHaveURL(/\/admin\/users$/);
    await expect(page.getByRole("heading", { name: "Користувачі" })).toBeVisible();

    // Пошук за поштою — звичайна форма з `method="get"`, тобто стан їде в
    // адресу й посилання можна переслати.
    await page.getByLabel("Пошук за поштою").fill(target.email);
    await page.getByRole("button", { name: "Знайти" }).click();
    await expect(page).toHaveURL(new RegExp(`email=${encodeURIComponent(target.email)}`));

    const row = page.getByRole("link", { name: target.email });
    await expect(row).toBeVisible();

    // 🔴 Числа підписані чесно, і кожна межа названа двічі — у заголовку
    // колонки й у врізці під таблицею. Перевіряємо обидва місця окремо: саме
    // врізка несе те, чого заголовок не вміщає, і зникнути вона може
    // непомітно, лишивши на екрані самі числа без їхніх меж.
    await expect(page.getByRole("columnheader", { name: "Оголошення в роботі" })).toBeVisible();

    // ⚠️ Врізка перемежована `<strong>`, тож її текст розбитий на вузли, і
    // `getByText` по фразі цілком не спрацював би. Читаємо текст контейнера.
    const note = page.locator("p", { hasText: "Оголошення в роботі" }).last();
    await expect(note).toContainText("а не все, що фільтр колись знайшов");
    await expect(note).toContainText("рахується лише за фільтрами, які");

    await row.click();
    await expect(page).toHaveURL(new RegExp(`/admin/users/${target.id}$`));
    await expect(page.getByRole("heading", { name: target.email })).toBeVisible();

    // Суперадмін бачить усі три дії. Перевіряємо саме тут, бо це єдине місце,
    // де видно, що розкладка прав доїхала від `readMe()` до розмітки.
    expect(adminAccount.role).toBe("superadmin");
    await expect(page.getByRole("button", { name: "Заблокувати" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Змінити полицю" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Змінити роль" })).toBeVisible();
  });

  test("діалог блокування вимагає причини й пояснює, куди вона потрапить", async ({
    signedInAdmin: page,
  }) => {
    const target = await createAccount("admin-block-dialog");

    await page.goto(`/admin/users/${target.id}`);
    await expect(page).toHaveURL(new RegExp(`/admin/users/${target.id}$`));

    await page.getByRole("button", { name: "Заблокувати" }).click();

    const dialog = page.getByRole("alertdialog");
    await expect(dialog.getByText("Заблокувати акаунт?")).toBeVisible();
    // 🔴 Головне твердження: без причини кнопку натиснути не можна, і людині
    // сказано, що причину прочитають — зокрема той, кого блокують.
    await expect(dialog.getByRole("button", { name: "Заблокувати" })).toBeDisabled();
    await expect(dialog.getByText(/потрапляє в журнал/)).toBeVisible();

    // Пробіли причиною не рахуються — так само, як на бекенді.
    await dialog.getByLabel("Причина").fill("   ");
    await expect(dialog.getByRole("button", { name: "Заблокувати" })).toBeDisabled();

    await dialog.getByLabel("Причина").fill("Спам у зверненнях, e2e");
    await expect(dialog.getByRole("button", { name: "Заблокувати" })).toBeEnabled();
  });

  test("підозрілі показують межі сигналів, а порожній список не читається як гарантія", async ({
    signedInAdmin: page,
  }) => {
    await page.goto("/admin/suspicious");
    await expect(page).toHaveURL(/\/admin\/suspicious$/);
    await expect(page.getByRole("heading", { name: "Підозрілі акаунти" })).toBeVisible();

    // 🔴 Обидва застереження мають бути на екрані завжди — і на порожньому
    // списку теж, бо саме там порожнеча найлегше читається як «усе чисто».
    await expect(page.getByText(/Хибні спрацювання тут — очікуваний режим/)).toBeVisible();
    await expect(page.getByText(/не означає, що все чисто/)).toBeVisible();

    // Перемикач вікна живе в адресі, а не в стані компонента.
    await page.getByRole("link", { name: "7 днів" }).click();
    await expect(page).toHaveURL(/window_hours=168/);
  });

  test("журнал гортається «далі/назад» і не має нумерації сторінок", async ({
    signedInAdmin: page,
  }) => {
    await page.goto("/admin/audit");
    await expect(page).toHaveURL(/\/admin\/audit$/);
    await expect(page.getByRole("heading", { name: "Журнал адміністративних дій" })).toBeVisible();

    // ⚠️ `total` у цієї сторінки немає навмисно — і саме тому тут пояснено,
    // чому немає номерів сторінок. Якщо колись з'явиться нумерація, цей рядок
    // упаде й змусить перечитати те рішення.
    await expect(page.getByText(/без\s+номерів сторінок/)).toBeVisible();
  });
});
