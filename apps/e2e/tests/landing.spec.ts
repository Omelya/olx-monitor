import { expect, test } from "../src/fixtures";

/**
 * Лендінг на `/` — публічне обличчя сервісу.
 *
 * Корінь відповідає двом різним людям, і перевіряти треба обидві відповіді:
 * гість бачить сторінку (а не форму входу, куди його гнав воротар до цієї
 * задачі), авторизований їде в застосунок. Друге твердження важливіше, ніж
 * здається: маршрут лежить у `PUBLIC_ROUTES`, тобто middleware його не
 * чіпає — редірект робить сама сторінка, і зламати його можна, не зачепивши
 * жодного іншого маршруту.
 *
 * Третій тест сторожить не лендінг, а воротаря: `"/"` у `PUBLIC_ROUTES`
 * звіряється тим самим `matches()`, що приймає й префікси, тож помилка в
 * ньому зробила б публічним **увесь** застосунок. Юніт-тест на це вже є
 * (`apps/web/test/routes-public.test.ts`), але він перевіряє копію функції —
 * тут те саме твердження перевіряється живим воротарем.
 */

test.describe("Лендінг", () => {
  test("гість бачить лендінг і йде з нього реєструватися", async ({ page }) => {
    await page.goto("/");

    // Саме лендінг, а не форма входу: до цієї задачі гостя звідси відкидало.
    await expect(page).toHaveURL(/\/$/);
    await expect(
      page.getByRole("heading", { level: 1, name: /Знаходьте потрібне оголошення/ }),
    ).toBeVisible();

    // Заголовок рівно один: ієрархія сторінки має лишитися осмисленою.
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);

    // Головний заклик веде на реєстрацію — і доводить це переходом, а не
    // атрибутом `href`.
    await page.getByRole("main").getByRole("link", { name: "Зареєструватися" }).first().click();

    await expect(page).toHaveURL(/\/register$/);
    await expect(page.getByRole("button", { name: "Створити акаунт" })).toBeVisible();
  });

  test("авторизованого з кореня веде в застосунок", async ({ signedIn: page }) => {
    await page.goto("/");

    await expect(page).toHaveURL(/\/filters$/);
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();
  });

  test("публічний корінь не відкрив застосунок гостю", async ({ page }) => {
    // Якби `"/"` у `PUBLIC_ROUTES` рахувався префіксом, воротар пропустив би
    // сюди будь-кого — і замість форми входу гість побачив би чужі фільтри.
    await page.goto("/filters");

    await expect(page).toHaveURL(/\/login\?next=%2Ffilters/);
  });
});
