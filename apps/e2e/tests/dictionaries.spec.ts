import { expect, test } from "../src/fixtures";
import { pickCombobox } from "../src/ui";

/**
 * Каскад довідників «область → місто → район».
 *
 * Перевіряється не «список завантажився», а три правила, кожне з яких без
 * тесту ламається мовчки:
 *
 * 1. місто не можна обрати, поки не обрано область — інакше воно нічого не
 *    знайде;
 * 2. зміна області **скидає** місто й район: місто з іншої області дає фільтр,
 *    який сумлінно застосовує обидва параметри й повертає порожню видачу;
 * 3. поле «Район» з'являється лише там, де райони справді є (13 міст із майже
 *    тридцяти тисяч).
 *
 * Дані беруться з кешу довідників, наповненого перед прогоном
 * (`scripts/seed_e2e_dictionaries.py`) — у живий OLX тести не ходять.
 */

test.describe("Каскад довідників", () => {
  test.beforeEach(async ({ signedIn: page }) => {
    await page.goto("/filters/new");
  });

  test("місто недоступне, поки не обрано область", async ({ signedIn: page }) => {
    const city = page.getByLabel("Місто", { exact: true });
    await expect(city).toBeDisabled();
    await expect(city).toHaveAttribute("placeholder", "спершу оберіть область");

    await pickCombobox(page, "Область", "Київська область");

    await expect(city).toBeEnabled();
  });

  test("зміна області скидає місто й район", async ({ signedIn: page }) => {
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickCombobox(page, "Район", "Оболонський");

    await pickCombobox(page, "Область", "Львівська область");

    await expect(page.getByLabel("Місто", { exact: true })).toHaveValue("");
    // Район зникає разом із містом: без міста його немає в кого спитати.
    await expect(page.getByLabel("Район", { exact: true })).toBeHidden();
  });

  test("зміна міста скидає лише район", async ({ signedIn: page }) => {
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickCombobox(page, "Район", "Печерський");

    await pickCombobox(page, "Місто", "Бровари");

    await expect(page.getByLabel("Область", { exact: true })).toHaveValue("Київська область");
    await expect(page.getByLabel("Район", { exact: true })).toBeHidden();
  });

  test("район показується лише там, де він є", async ({ signedIn: page }) => {
    await pickCombobox(page, "Область", "Київська область");

    await pickCombobox(page, "Місто", "Київ");
    await expect(page.getByLabel("Район", { exact: true })).toBeVisible();

    await pickCombobox(page, "Місто", "Біла Церква");
    await expect(page.getByLabel("Район", { exact: true })).toBeHidden();
  });

  test("категорія шукається і за назвою розділу", async ({ signedIn: page }) => {
    const input = page.getByLabel("Категорія", { exact: true });
    await input.click();
    await input.fill("Електроніка");

    // Пошук іде і по назві, і по шляху предків — тому запит «Електроніка»
    // знаходить не лише сам розділ, а і його нащадків.
    await expect(page.getByRole("option").first()).toBeVisible();
    const options = await page.getByRole("option").count();
    expect(options).toBeGreaterThan(1);
  });
});
