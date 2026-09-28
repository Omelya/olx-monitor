import { createFilter, listFilters } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { expandSection, pickCombobox, pickSelect, serverAction } from "../src/ui";

/**
 * Життєвий цикл фільтра в інтерфейсі: створення, редагування, вимикання,
 * видалення.
 *
 * Створення йде **через форму, з комбобоксами**, бо саме вона тут і
 * перевіряється: категорію й місто користувач обирає зі списку на дві тисячі
 * позицій, і зламаний комбобокс означає, що фільтр створити неможливо. Решта
 * тестів готує фільтри через API — там форма вже перевірена.
 */

test.describe("Фільтри", () => {
  test("порожній список веде до створення першого фільтра", async ({ signedIn: page }) => {
    await page.goto("/filters");

    await expect(page.getByRole("heading", { name: "Поки що жодного фільтра" })).toBeVisible();
    await page.getByRole("link", { name: "Створити перший фільтр" }).click();

    await expect(page).toHaveURL(/\/filters\/new$/);
    await expect(page.getByRole("heading", { name: "Новий фільтр" })).toBeVisible();
  });

  test("створення фільтра через комбобокси довідників", async ({ signedIn: page, account }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("iPhone 15 у Києві");
    await page.getByLabel("Пошуковий запит").fill("iphone 15 pro");

    await pickCombobox(page, "Категорія", "Телефони");
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");

    // Ціна й періодичність — у власних згорнутих секціях, тож дорога до них
    // така сама, як у людини: розгорнути потрібну групу.
    await expandSection(page, "Ціна");
    // `exact` тут обов'язковий: у категорії з додатковими фільтрами поруч
    // з'являються поля на кшталт «Загальна площа від, м²».
    await page.getByLabel("Від", { exact: true }).fill("5000");
    await page.getByLabel("До", { exact: true }).fill("20000");
    await pickSelect(page, "Валюта", "UAH");

    await expandSection(page, "Перевірка");
    await pickSelect(page, "Як часто перевіряти", "кожні 10 хвилин");

    await page.getByRole("button", { name: "Створити фільтр" }).click();

    await expect(page).toHaveURL(/\/filters$/);
    // `exact` обов'язковий: у картці фільтра дві посилки з його назвою —
    // заголовок і кнопка-олівець з `aria-label="Редагувати фільтр «…»"`.
    await expect(page.getByRole("link", { name: "iPhone 15 у Києві", exact: true })).toBeVisible();

    // Головне тут — що з комбобоксів у бекенд поїхали id, а не назви.
    const saved = await listFilters(account);
    expect(saved).toHaveLength(1);
    expect(saved[0]?.params).toMatchObject({
      query: "iphone 15 pro",
      region_id: 25,
      city_id: 268,
      price_from: 5000,
      price_to: 20000,
      currency: "UAH",
    });
    expect(saved[0]?.check_interval_seconds).toBe(600);
  });

  test("форма не пускає порожній фільтр", async ({ signedIn: page }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Усе на світі");
    await page.getByRole("button", { name: "Створити фільтр" }).click();

    await expect(page.getByText(/Заповніть хоча б пошуковий запит/)).toBeVisible();
    await expect(page).toHaveURL(/\/filters\/new$/);
  });

  test("редагування зберігає нову назву й періодичність", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Старе ім'я", { query: "ноутбук" });

    await page.goto(`/filters/${filter.id}`);
    await page.getByLabel("Назва фільтра").fill("Нове ім'я");
    await expandSection(page, "Перевірка");
    await pickSelect(page, "Як часто перевіряти", "щогодини");
    await page.getByRole("button", { name: "Зберегти зміни" }).click();

    await expect(page).toHaveURL(/\/filters$/);
    await expect(page.getByRole("link", { name: "Нове ім'я", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "Старе ім'я", exact: true })).toBeHidden();

    const [saved] = await listFilters(account);
    expect(saved?.name).toBe("Нове ім'я");
    expect(saved?.check_interval_seconds).toBe(3600);
  });

  test("перемикач активності переживає перезавантаження", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Вимикаємо", { query: "велосипед" });

    await page.goto("/filters");
    const toggle = page.getByRole("switch", { name: `Вимкнути фільтр «${filter.name}»` });
    await expect(toggle).toBeChecked();

    // 🔴 Очікування ставиться **до** кліка — та сама гонка, що й у
    // `watches.spec.ts` (роадмап, розділ 7.9, п. 23).
    //
    // Підпис перемикача змінюється оптимістично (`useOptimistic`), тож
    // твердження нижче справджується ще до того, як Server Action доїде до
    // API, — доказом «дію прийнято» воно, всупереч колишньому коментарю, не є.
    // `page.reload()` одразу після нього скасовував запит, що лишався
    // в польоті, і сторінка перечитувалась зі старим `is_active`.
    const disabled = serverAction(page);
    await toggle.click();

    await expect(
      page.getByRole("switch", { name: `Увімкнути фільтр «${filter.name}»` }),
    ).not.toBeChecked();

    await disabled;

    await page.reload();
    await expect(
      page.getByRole("switch", { name: `Увімкнути фільтр «${filter.name}»` }),
    ).not.toBeChecked();
    expect((await listFilters(account))[0]?.is_active).toBe(false);
  });

  test("видалення питає підтвердження й прибирає фільтр", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "На видалення", { query: "самокат" });

    await page.goto("/filters");
    await page.getByRole("button", { name: `Видалити фільтр «${filter.name}»` }).click();

    const dialog = page.getByRole("alertdialog");
    await expect(dialog.getByText(`Видалити «${filter.name}»?`)).toBeVisible();
    await dialog.getByRole("button", { name: "Видалити" }).click();

    await expect(page.getByRole("heading", { name: "Поки що жодного фільтра" })).toBeVisible();
    expect(await listFilters(account)).toHaveLength(0);
  });

  test("скасування в діалозі лишає фільтр на місці", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Не чіпати", { query: "гітара" });

    await page.goto("/filters");
    await page.getByRole("button", { name: `Видалити фільтр «${filter.name}»` }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Скасувати" }).click();

    await expect(page.getByRole("link", { name: filter.name, exact: true })).toBeVisible();
    expect(await listFilters(account)).toHaveLength(1);
  });

  /**
   * Навігація як спосіб дістатися фільтрів. До появи пункту «Фільтри» єдиним
   * шляхом сюди був логотип, про що треба було здогадатися.
   *
   * Тест іде через sidebar: viewport за замовчуванням — 1280px
   * (`playwright.config.ts`), тобто ширина, на якій панель постійно відкрита.
   * Мобільний шлях до тих самих розділів перевіряє `header.spec.ts`.
   */
  test("пункт «Фільтри» в навігації веде до списку й стає поточним", async ({ signedIn: page }) => {
    await page.goto("/history");

    const nav = page.getByRole("navigation", { name: "Розділи" });
    const filters = nav.getByRole("link", { name: "Фільтри" });
    // Поки ми в історії, поточний розділ — не «Фільтри».
    await expect(filters).not.toHaveAttribute("aria-current", "page");

    await filters.click();

    await expect(page).toHaveURL(/\/filters$/);
    await expect(filters).toHaveAttribute("aria-current", "page");
    await expect(nav.getByRole("link", { name: "Історія" })).not.toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  /**
   * Підсвічування працює за префіксом, тож вкладені сторінки фільтра лишаються
   * у своєму розділі — інакше на `/filters/new` навігація показувала б, що ти
   * ніде.
   */
  test("вкладені сторінки фільтра лишають «Фільтри» поточним розділом", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Вкладена сторінка", { query: "намет" });
    const filters = page
      .getByRole("navigation", { name: "Розділи" })
      .getByRole("link", { name: "Фільтри" });

    await page.goto("/filters/new");
    await expect(filters).toHaveAttribute("aria-current", "page");

    await page.goto(`/filters/${filter.id}`);
    await expect(filters).toHaveAttribute("aria-current", "page");
  });
});
