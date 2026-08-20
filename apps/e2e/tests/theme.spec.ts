import { expect, test } from "../src/fixtures";

/**
 * Тема: система / світла / темна.
 *
 * Головне, що тут перевіряється, — не «перемикач перемикає», а **межа між
 * системою й вибором користувача**. Раніше перемикач мав два стани, і перший
 * же клік назавжди відрізав застосунок від теми телефона: явний вибір осідав
 * у localStorage, і повернутися до «як у системі» було неможливо. Тому кожен
 * сценарій нижче закінчується не кліком, а зміною `emulateMedia` — тобто
 * питанням «а чи слухає застосунок систему далі?».
 *
 * Тести навмисно ганяються на `/login`: тема живе в кореневому layout і не
 * залежить від сесії, а гостьова сторінка не тягне за собою ні API, ні даних.
 *
 * ⚠️ Кожен тест починається з чистого контексту (Playwright дає новий профіль
 * на тест), тож localStorage порожній — це і є стан «користувач ще не обрав».
 */

/** Клас `dark` на `<html>` — те, за чим Tailwind малює темну тему. */
function html(page: import("@playwright/test").Page) {
  return page.locator("html");
}

/** Перемикач у шапці. Шукаємо за роллю: підпис змінюється разом зі станом. */
function themeButton(page: import("@playwright/test").Page) {
  return page.getByRole("button", { name: /^Тема:/ });
}

/**
 * Дочекатися, поки перемикач опиниться в потрібному стані.
 *
 * `data-theme-choice` — це **обране** (`system` / `light` / `dark`), а не
 * отримане. Саме його й треба перевіряти: у режимі «система» при темному
 * телефоні сторінка темна, але вибір лишається `system`, і сплутати ці дві
 * речі — рівно та помилка, від якої цей файл і стереже.
 */
async function expectChoice(
  page: import("@playwright/test").Page,
  choice: "system" | "light" | "dark",
) {
  await expect(themeButton(page)).toHaveAttribute("data-theme-choice", choice);
}

/** Клікати, доки перемикач не стане в потрібний стан (цикл із трьох). */
async function chooseTheme(
  page: import("@playwright/test").Page,
  choice: "system" | "light" | "dark",
) {
  const button = themeButton(page);
  // Перемикач з'являється лише після монтування — до того там заглушка.
  await expect(button).toBeVisible();
  for (let attempt = 0; attempt < 3; attempt++) {
    if ((await button.getAttribute("data-theme-choice")) === choice) {
      return;
    }
    await button.click();
  }
  await expectChoice(page, choice);
}

test.describe("Тема під систему", () => {
  test("без вибору користувача сторінка йде за системною темною", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/login");

    await expect(html(page)).toHaveClass(/\bdark\b/);
    // Іконка й підпис показують саме «система», а не місяць: вибору ще не було.
    await expectChoice(page, "system");
  });

  test("без вибору користувача сторінка йде за системною світлою", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/login");

    await expect(html(page)).not.toHaveClass(/\bdark\b/);
    await expectChoice(page, "system");
  });

  test("вибір «світла» перебиває темну систему й переживає перезавантаження", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/login");
    await expect(html(page)).toHaveClass(/\bdark\b/);

    await chooseTheme(page, "light");
    await expect(html(page)).not.toHaveClass(/\bdark\b/);

    // Головне в цьому тесті: вибір лежить у localStorage, а не в пам'яті вкладки.
    await page.reload();
    await expectChoice(page, "light");
    await expect(html(page)).not.toHaveClass(/\bdark\b/);
  });

  test("вибір «темна» тримається при світлій системі", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/login");

    await chooseTheme(page, "dark");
    await expect(html(page)).toHaveClass(/\bdark\b/);

    await page.reload();
    await expectChoice(page, "dark");
    await expect(html(page)).toHaveClass(/\bdark\b/);
  });

  test("повернення в «Система» знову віддає тему телефону — в обидва боки", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/login");

    // Спершу зробимо явний вибір, який суперечить системі, — саме з цього
    // стану раніше не було виходу взагалі.
    await chooseTheme(page, "light");
    await expect(html(page)).not.toHaveClass(/\bdark\b/);

    await chooseTheme(page, "system");
    // Система темна — отже сторінка знову темна, без перезавантаження.
    await expect(html(page)).toHaveClass(/\bdark\b/);

    // Телефон перемкнувся на світлу — застосунок має піти слідом.
    await page.emulateMedia({ colorScheme: "light" });
    await expect(html(page)).not.toHaveClass(/\bdark\b/);
    await expectChoice(page, "system");

    // І назад: це не одноразове спрацювання, а справжня підписка на систему.
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(html(page)).toHaveClass(/\bdark\b/);
    await expectChoice(page, "system");

    // Після перезавантаження «система» лишається системою.
    await page.reload();
    await expectChoice(page, "system");
    await expect(html(page)).toHaveClass(/\bdark\b/);
  });

  test("темна тема доходить до нативних контролів через color-scheme", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/login");
    await expect(html(page)).toHaveClass(/\bdark\b/);

    // Без `color-scheme: dark` на `.dark` браузер малює скролбари, поля вводу
    // й автозаповнення світлими — темна сторінка з білою смугою збоку.
    await expect
      .poll(() =>
        page.evaluate(() => getComputedStyle(document.documentElement).colorScheme.trim()),
      )
      .toBe("dark");
  });
});
