import { listFilters } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { pickCombobox, pickSelect } from "../src/ui";

/**
 * Радіус пошуку («місто **і N км навколо**») наскрізь: форма → `params` → картка.
 *
 * Перевіряються не «поле намалювалося», а чотири правила, і кожне з них
 * ламається тихо — фільтром, який шукає не те, що просила людина:
 *
 * 1. **Без міста радіуса немає взагалі.** OLX валідує цю залежність строго:
 *    `distance` без `city_id` — 400 `Distance without location not allowed`, і
 *    область як якір **не годиться** (`docs/olx-api/README.md`, §3.6.3).
 *    Сказати про це у формі дешевше, ніж витратити запит у чужий продакшн на
 *    гарантовану помилку.
 * 2. **Обраний радіус видно в картці.** Це задане звуження, і мовчати про
 *    нього не можна так само, як про місто.
 * 3. **«Тільки моє місто» (`0`) прибирає радіус**, а не зберігає нуль: у OLX це
 *    одне й те саме (§3.6.2), і «без фільтра» в цьому проєкті скрізь означає
 *    відсутність ключа в JSONB (у відповіді API — явний `null`, див. нижче).
 * 4. **Район і радіус — взаємовиключні у формі.** Разом вони працюють, але
 *    радіус тоді відлічується **від району**, а не від центру міста (§3.6.4 —
 *    14927 проти 15373 на тих самих 30 км). Бекенд таку пару приймає навмисно;
 *    розводить їх форма.
 *
 * Гео беруться з кешу, наповненого перед прогоном (`seed_e2e_dictionaries.py`),
 * тож у живий OLX тести не ходять.
 */

const RADIUS = "Радіус пошуку";

test.describe("Радіус пошуку", () => {
  test("без міста поля радіуса немає", async ({ signedIn: page }) => {
    await page.goto("/filters/new");

    // Ні на порожній формі…
    await expect(page.getByLabel(RADIUS, { exact: true })).toBeHidden();

    // …ні коли обрана сама лише область: `region_id` як якір OLX не приймає.
    await pickCombobox(page, "Область", "Київська область");
    await expect(page.getByLabel(RADIUS, { exact: true })).toBeHidden();

    await pickCombobox(page, "Місто", "Київ");
    await expect(page.getByLabel(RADIUS, { exact: true })).toBeVisible();
  });

  test("місто → радіус → збереження → ярлик у картці", async ({ signedIn: page, account }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Ноутбук навколо Києва");
    await page.getByLabel("Пошуковий запит").fill("ноутбук");
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickSelect(page, RADIUS, "+30 км");

    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // У бекенд поїхало число в кілометрах, а не ярлик і не рядок.
    const saved = await listFilters(account);
    expect(saved[0]?.params).toMatchObject({ city_id: 268, distance: 30 });

    const card = page.getByRole("listitem").filter({ hasText: "Ноутбук навколо Києва" }).first();
    await expect(card.getByTitle("радіус: +30 км")).toBeVisible();

    await page.screenshot({ path: "screenshots/filter-distance-card.png", fullPage: true });
  });

  test("«тільки моє місто» прибирає ключ, а не зберігає нуль", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Тільки Київ");
    await page.getByLabel("Пошуковий запит").fill("ноутбук");
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    // Спершу радіус є — щоб перевірялося саме повернення до нуля, а не те,
    // що поля ніхто не чіпав.
    await pickSelect(page, RADIUS, "+50 км");
    await pickSelect(page, RADIUS, "тільки моє місто");

    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // ⚠️ Перевіряється **значення**, а не наявність ключа: у JSONB `distance`
    // після цього справді немає (`dump_params` викидає `None`), але `FilterRead`
    // — це Pydantic-модель, і у відповіді API незадані поля приходять явними
    // `null`. Так клієнт бачить повний перелік полів; «прибрано» тут — це саме
    // `null`, а не відсутній ключ.
    const saved = await listFilters(account);
    expect(saved[0]?.params).toMatchObject({ city_id: 268 });
    expect(saved[0]?.params?.distance ?? null).toBeNull();

    const card = page.getByRole("listitem").filter({ hasText: "Тільки Київ" }).first();
    await expect(card.getByTitle(/^радіус:/)).toBeHidden();
  });

  test("радіус і район взаємовиключні", async ({ signedIn: page }) => {
    await page.goto("/filters/new");

    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickCombobox(page, "Район", "Печерський");

    // Обраний радіус ховає район: OLX міряв би відстань від нього, а не від
    // міста, і людина отримала б не те коло, на яке розраховувала.
    await pickSelect(page, RADIUS, "+30 км");
    await expect(page.getByLabel("Район", { exact: true })).toBeHidden();

    // І навпаки — передумати можна: «тільки моє місто» повертає район.
    await pickSelect(page, RADIUS, "тільки моє місто");
    await expect(page.getByLabel("Район", { exact: true })).toBeVisible();
  });

  test("зміна міста скидає радіус разом із районом", async ({ signedIn: page }) => {
    await page.goto("/filters/new");

    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickSelect(page, RADIUS, "+15 км");

    await pickCombobox(page, "Місто", "Бровари");

    // Радіус лишається доступним (місто ж є), але повертається до «без радіуса»:
    // 15 км навколо Києва і навколо Броварів — різні кола.
    await expect(page.getByLabel(RADIUS, { exact: true })).toHaveText(/тільки моє місто/);
  });

  test("збережений радіус повертається у форму при редагуванні", async ({ signedIn: page }) => {
    await page.goto("/filters/new");

    await page.getByLabel("Назва фільтра").fill("Радіус на редагування");
    await page.getByLabel("Пошуковий запит").fill("велосипед");
    await pickCombobox(page, "Область", "Київська область");
    await pickCombobox(page, "Місто", "Київ");
    await pickSelect(page, RADIUS, "+75 км");
    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // Саме олівець, а не назва: клік на назву веде у стрічку оголошень фільтра
    // (`filterListingsRoute`), і форми редагування там немає.
    await page.getByRole("link", { name: "Редагувати фільтр «Радіус на редагування»" }).click();

    // Головне: збережене значення видно в полі, а не «тільки моє місто».
    // Інакше збереження назви тихо скидало б радіус.
    await expect(page.getByLabel(RADIUS, { exact: true })).toHaveText(/\+75 км/);
    // І воно не значиться серед «параметрів, яких немає у формі».
    await expect(page.getByText(/параметри, яких немає у формі/)).toBeHidden();
  });
});
