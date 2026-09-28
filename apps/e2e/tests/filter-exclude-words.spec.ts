import { listFilters } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { serverAction } from "../src/ui";

/**
 * Виключні слова у формі фільтра: від набраного тексту до збереженого списку.
 *
 * Фільтр, який неможливо налаштувати з інтерфейсу, до користувача не доїжджає,
 * тому тут перевіряється не «поле намалювалося», а три речі, кожна з яких
 * ламається тихо:
 *
 * 1. **Те, що набрала людина, і те, що збереглося, — один список.** Форма
 *    приводить слова до того самого вигляду, що й бекенд (нижній регістр, без
 *    повторів і порожніх рядків); розходження тут показувало б на екрані одне,
 *    а зберігало інше.
 * 2. **Редагування нічого не губить.** Поле заповнюється зі збереженого
 *    списку, а `PUT` замінює його цілком — тобто «відкрив і зберіг» мусить
 *    лишити фільтр таким самим, а не порожнім.
 * 3. **Межі видно до відправки.** Забагато слів — помилка під самим полем, а
 *    не 422 після походу на бекенд.
 *
 * Сам відсів видачі тут не перевіряється й перевірятися не може: він живе у
 * воркері, між `_fetch` і `_store`, і його тримають тести
 * `apps/api/tests/test_exclude_words.py`.
 */

// `exact` обов'язковий: поле має тултіп-підказку з іменем-надмножиною
// (`${label}: докладніше`), і нестрогий getByLabel матчить обидва елементи.
const FIELD = "Виключити оголошення зі словами";

test.describe("Виключні слова", () => {
  test("набране у формі зберігається нормалізованим списком", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("iPhone без запчастин");
    await page.getByLabel("Пошуковий запит").fill("iphone 15");
    // Навмисно неохайно: різний регістр, повтор, порожній рядок, пробіли по
    // краях — рівно те, як люди й заповнюють такі поля.
    await page
      .getByLabel(FIELD, { exact: true })
      .fill("На Запчастини\n\nрозбитий\n  РОЗБИТИЙ  \nне робочий");

    const created = serverAction(page);
    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await created;
    await expect(page).toHaveURL(/\/filters$/);

    const saved = await listFilters(account);
    expect(saved[0]?.exclude_words).toEqual(["на запчастини", "розбитий", "не робочий"]);
    // Головне структурне правило: в `params` (тобто в запиті до OLX) їх немає.
    expect(saved[0]?.params).not.toHaveProperty("exclude_words");
  });

  test("редагування показує збережене й не губить його", async ({ signedIn: page, account }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Ноутбук без биття");
    await page.getByLabel("Пошуковий запит").fill("ноутбук");
    await page.getByLabel(FIELD, { exact: true }).fill("розбитий\nна запчастини");
    const createdAction = serverAction(page);
    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await createdAction;
    await expect(page).toHaveURL(/\/filters$/);

    const [created] = await listFilters(account);
    await page.goto(`/filters/${created!.id}`);

    // Рівно те, що збереглося, — рядок у рядок.
    await expect(page.getByLabel(FIELD, { exact: true })).toHaveValue("розбитий\nна запчастини");
    await page.screenshot({ path: "screenshots/filter-exclude-words-form.png", fullPage: true });

    // «Відкрив і зберіг» не має нічого стирати, хоча `PUT` замінює список цілком.
    const savedAction = serverAction(page);
    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await savedAction;
    await expect(page).toHaveURL(/\/filters$/);

    const saved = await listFilters(account);
    expect(saved[0]?.exclude_words).toEqual(["розбитий", "на запчастини"]);
  });

  test("забагато слів — помилка під полем, без походу на бекенд", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Забагато слів");
    await page.getByLabel("Пошуковий запит").fill("ноутбук");
    await page
      .getByLabel(FIELD, { exact: true })
      .fill(Array.from({ length: 51 }, (_, index) => `слово${index}`).join("\n"));

    await page.getByRole("button", { name: "Створити фільтр" }).click();

    await expect(page.getByText(/Забагато виключних слів/)).toBeVisible();
    await page.screenshot({ path: "screenshots/filter-exclude-words-limit.png", fullPage: true });
    // Форма лишилася на місці, а фільтр не створився.
    await expect(page).toHaveURL(/\/filters\/new$/);
    expect(await listFilters(account)).toHaveLength(0);
  });
});
