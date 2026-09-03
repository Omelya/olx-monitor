import type { Locator, Page } from "@playwright/test";

import { createFilter, listFilters } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { expandSection, pickCombobox, pickMultiSelect } from "../src/ui";

/**
 * Секція «Додаткові фільтри» — поля, які має саме обрана категорія.
 *
 * Перевіряються не «поля намалювалися», а чотири правила, кожне з яких
 * ламається мовчки:
 *
 * 1. значення додаткового фільтра доживає до бекенда й повертається у форму
 *    (заради цього вся хвиля задач: житлову площу будинку більше не треба
 *    вписувати в JSON руками);
 * 2. **редагування не стирає чуже** — `PUT /filters/{id}` замінює `params`
 *    цілком, і форма, яка збирала б їх зі своїх полів, тихо викидала б
 *    `sort_by` і категорійні фільтри (`state`/`owner_type` із задачі #475 уже
 *    власні поля форми — див. окремий тест нижче);
 * 3. порожнє поле **прибирає ключ**, а не шле порожній рядок чи `0`: для OLX
 *    `filter_bool_*=0` — це явне «ні», а не «без фільтра»;
 * 4. зміна категорії прибирає несумісні фільтри — з чужим ключем OLX
 *    відповідає 400 і фільтр перестає працювати взагалі.
 *
 * Категорії справжні й лежать у снімку довідників: 1602 «Продаж будинків»,
 * 108 «Легкові автомобілі», 1610 «Комерційна нерухомість» (додаткових фільтрів
 * не має — крім ціни, яку форма показує власною секцією).
 *
 * Дорогою тести знімають екрани в `screenshots/` — там видно кожен стан секції.
 */

/** Підпис поля діапазону: `«Загальна площа» + «від» + одиниця`. */
const AREA_FROM = "Загальна площа від, м²";
const AREA_TO = "Загальна площа до, м²";

/**
 * Марка телефону в категорії 85 — російською: перекладу для цього рядка в
 * словнику немає (`label_uk: null`), і це нормальний стан, а не недогляд.
 */
const BRAND = "Марка телефона";

/**
 * Заголовок згорнутої секції з категорійними полями.
 *
 * Форма — акордеон, і розгорнута на старті лише «Що шукаємо»
 * (`DEFAULT_OPEN_GROUPS` у `components/filters/filter-form.tsx`). Категорійні
 * поля лежать у власній секції, тож дорога до них у тесті така сама, як у
 * людини: обрати категорію → розгорнути секцію.
 */
const CATEGORY_SECTION = "Фільтри категорії";

/**
 * Панель конкретної секції акордеона.
 *
 * Раніше секції були `<fieldset>` з легендою, і їх знаходили як
 * `getByRole("group", { name: "Додаткові фільтри" })`. Після переходу на
 * акордеон (форма — `<div>`-и Base UI) такої ролі більше немає, і той локатор
 * не знаходив нічого: `toHaveCount(0)` на ньому справджувався б і тоді, коли
 * поле насправді є. Тому область беремо від панелі акордеона — це вона
 * містить рівно поля цієї секції.
 *
 * Скоупити варто не лише пошук полів: підпис під заголовком тригера повторює
 * обрані значення («Стан і продавець · вживані · приватні»), тож пошук такого
 * слова по всій сторінці знаходить і його, і сам чип.
 */
function section(page: Page, name: string): Locator {
  return page
    .locator('[data-slot="accordion-item"]')
    .filter({ has: page.getByRole("button", { name: new RegExp(`^${name}`) }) })
    .locator('[data-slot="accordion-content"]');
}

/** Панель секції категорійних полів — найчастіша область у цьому файлі. */
function categorySection(page: Page): Locator {
  return section(page, CATEGORY_SECTION);
}

test.describe("Додаткові фільтри категорії", () => {
  test("площа будинку зберігається й повертається у форму", async ({ signedIn: page, account }) => {
    await page.goto("/filters/new");
    await page.getByLabel("Назва фільтра").fill("Будинок від 120 м²");
    await pickCombobox(page, "Категорія", "Продаж будинків");
    await expandSection(page, CATEGORY_SECTION);

    const areaFrom = page.getByLabel(AREA_FROM, { exact: true });
    await expect(areaFrom).toBeVisible();
    await areaFrom.fill("120");
    await page.getByLabel(AREA_TO, { exact: true }).fill("300");

    await page.screenshot({ path: "screenshots/dynamic-filters-houses.png", fullPage: true });

    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // Ключі саме такі, як їх розуміє OLX: `name:from` / `name:to`, числами.
    const [saved] = await listFilters(account);
    expect(saved?.params).toMatchObject({
      category_id: 1602,
      "filter_float_total_area:from": 120,
      "filter_float_total_area:to": 300,
    });

    // У списку значення видно українською назвою, а не сирим ім'ям OLX.
    // `.first()` — бо ярлик вкладений, і текст є і в ньому, і в його обгортці.
    await expect(page.getByText("Загальна площа:").first()).toBeVisible();
    await page.screenshot({ path: "screenshots/dynamic-filters-list.png", fullPage: true });

    // І найголовніше: відкрили на редагування — значення на місці.
    await page.goto(`/filters/${saved?.id}`);
    await expandSection(page, CATEGORY_SECTION);
    await expect(page.getByLabel(AREA_FROM, { exact: true })).toHaveValue("120");
    await expect(page.getByLabel(AREA_TO, { exact: true })).toHaveValue("300");
  });

  test("категорія авто дає свої поля — рік, пробіг і переліки", async ({ signedIn: page }) => {
    await page.goto("/filters/new");
    await pickCombobox(page, "Категорія", "Легкові автомобілі");
    await expandSection(page, CATEGORY_SECTION);

    await page.getByLabel("Рік випуску від", { exact: true }).fill("2015");
    await page.getByLabel("Пробіг до, тис.км.", { exact: true }).fill("150");
    // Уся родина `filter_enum_*` — мультиселект, навіть коли OLX типізує її як
    // `select`: арність бере з `multiple`, а не з `kind` (§3.5.3). Тому «Вид
    // палива» (`select`) і «Комфорт» (`multiselect`) — той самий контрол, і
    // значення живуть у випадному списку, а не окремими чекбоксами.
    await expect(page.getByLabel("Вид палива", { exact: true })).toBeVisible();
    await pickMultiSelect(page, "Комфорт", "Кондиціонер");

    await page.screenshot({ path: "screenshots/dynamic-filters-cars.png", fullPage: true });
  });

  test("смартфони: дві марки їдуть масивом і повертаються у форму", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");
    await page.getByLabel("Назва фільтра").fill("Apple або Samsung");
    await pickCombobox(page, "Категорія", "Смартфони / мобільні телефони");
    await expandSection(page, CATEGORY_SECTION);

    // Мультивибором малюються саме `filter_enum_*` — попри `kind: "select"`
    // від OLX. Це головне правило задачі: арність із `kind` не виводиться.
    // ⚠️ «Марка телефона» — російською навмисно: перекладу для цього рядка в
    // словнику немає (`label_uk: null`), і показувати треба `label_uk ?? label`.
    await expect(page.getByLabel(BRAND, { exact: true })).toBeVisible();
    await expect(page.getByLabel("Операційна система", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Діагональ екрана", { exact: true })).toBeVisible();

    // А ось цих двох у секції бути не має: у форми для них власні поля, і
    // бекенд позначив їх `form_provided`. Дубль означав би поле, яке іноді
    // мовчки нічого не робить.
    // Область пошуку — саме панель секції, а не вся сторінка: `Ціна` і `Стан`
    // у формі є, але власними полями в інших секціях, і пошук по всій
    // сторінці знаходив би їх завжди.
    const section = categorySection(page);
    await expect(section.getByLabel(/Ціна/)).toHaveCount(0);
    await expect(section.getByLabel(/Стан/)).toHaveCount(0);

    await pickMultiSelect(page, BRAND, "Apple");
    await pickMultiSelect(page, BRAND, "Samsung");
    await page.screenshot({ path: "screenshots/dynamic-filters-phones.png", fullPage: true });

    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // Сирий ключ OLX і **масив** — без індексів `[0]`/`[1]` на фронтенді:
    // індексує бекенд. Повторений ключ `x=a&x=b` OLX мовчки зводить до одного.
    const [saved] = await listFilters(account);
    const brands = (saved?.params as Record<string, unknown>)[
      "filter_enum_mobile_phone_manufacturer"
    ];
    expect(Array.isArray(brands)).toBe(true);
    expect(brands).toHaveLength(2);
    expect(saved?.params).toMatchObject({ category_id: 85 });

    // Відкрили на редагування — обидві марки на місці.
    await page.goto(`/filters/${saved?.id}`);
    await expandSection(page, CATEGORY_SECTION);
    await expect(page.getByText("Apple", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Samsung", { exact: true }).first()).toBeVisible();
    await page.screenshot({ path: "screenshots/dynamic-filters-phones-edit.png", fullPage: true });

    // Змінили категорію — марки зникли: з ключем чужої категорії OLX дає 400.
    await pickCombobox(page, "Категорія", "Легкові автомобілі");
    await expect(page.getByLabel(BRAND, { exact: true })).toBeHidden();
    await page.screenshot({
      path: "screenshots/dynamic-filters-phones-switched.png",
      fullPage: true,
    });
  });

  test("категорія без додаткових фільтрів не показує секцію", async ({ signedIn: page }) => {
    await page.goto("/filters/new");
    await pickCombobox(page, "Категорія", "Комерційна нерухомість");

    // Порожня секція «нічого не знайдено» була б брехнею: у цієї категорії
    // додаткових фільтрів немає взагалі, і це нормальний стан.
    // Немає самого тригера секції — тобто її не намалювали взагалі. Перевіряти
    // «поля не видно» тут не можна: у згорнутої секції вони теж не видні.
    await expect(
      page.getByRole("button", { name: new RegExp(`^${CATEGORY_SECTION}`) }),
    ).toHaveCount(0);
    await expect(page.getByLabel("Назва фільтра")).toBeVisible();

    await page.screenshot({ path: "screenshots/dynamic-filters-none.png", fullPage: true });
  });

  test("зміна категорії прибирає несумісний фільтр і каже про це", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/filters/new");
    await page.getByLabel("Назва фільтра").fill("Спершу будинок, потім авто");
    await pickCombobox(page, "Категорія", "Продаж будинків");
    await expandSection(page, CATEGORY_SECTION);
    await page.getByLabel(AREA_FROM, { exact: true }).fill("150");

    await pickCombobox(page, "Категорія", "Легкові автомобілі");

    await expect(page.getByLabel(AREA_FROM, { exact: true })).toBeHidden();
    await expect(page.getByText(/тому їх прибрано/).first()).toContainText("Загальна площа");
    await page.screenshot({ path: "screenshots/dynamic-filters-switched.png", fullPage: true });

    await page.getByRole("button", { name: "Створити фільтр" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // Ключ чужої категорії не має поїхати в OLX: він дає 400 на весь запит.
    const [saved] = await listFilters(account);
    expect(saved?.params).toMatchObject({ category_id: 108 });
    expect(saved?.params).not.toHaveProperty("filter_float_total_area:from");
  });

  test("редагування назви не стирає ні категорійні фільтри, ні параметри поза формою", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Старе ім'я", {
      category_id: 1602,
      "filter_float_total_area:from": 90,
      filter_enum_heating: ["individual_gas"],
      state: ["used"],
      owner_type: "private",
      // `sort_by` у формі немає взагалі — має переїхати як є.
      sort_by: "created_at:desc",
    });

    await page.goto(`/filters/${filter.id}`);
    await expandSection(page, CATEGORY_SECTION);
    await expandSection(page, "Стан і продавець");
    // Дочекатися, поки секція побудується: інакше зберегли б форму, яка ще не
    // знає про категорійні поля, і тест перевіряв би не те.
    await expect(page.getByLabel(AREA_FROM, { exact: true })).toHaveValue("90");
    // Мультиселект показує обране чипами поруч з інпутом, а не текстом самого
    // інпута, — тому шукаємо саме чип.
    await expect(page.getByText("Індивідуальне газове", { exact: true })).toBeVisible();
    // `state`/`owner_type` — уже власні поля форми (задача #475), і форма
    // мала прочитати збережені значення, а не тільки не стерти їх.
    // Шукаємо саме чип усередині секції, а не будь-де на сторінці: підпис
    // згорнутого тригера («Стан і продавець · вживані · приватні») містить те
    // саме слово, і нескопійований `getByText` ловив би обидва.
    await expect(
      section(page, "Стан і продавець").getByText("вживані", { exact: true }),
    ).toBeVisible();
    await expect(page.getByLabel("Тип продавця", { exact: true })).toHaveText(/приватні/);

    await page.getByLabel("Назва фільтра").fill("Нове ім'я");
    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    const [saved] = await listFilters(account);
    expect(saved?.name).toBe("Нове ім'я");
    expect(saved?.params).toMatchObject({
      category_id: 1602,
      "filter_float_total_area:from": 90,
      filter_enum_heating: ["individual_gas"],
      state: ["used"],
      owner_type: "private",
      sort_by: "created_at:desc",
    });
  });

  test("очищене поле діапазону прибирає ключ, а не шле порожній рядок", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Площа з обох боків", {
      category_id: 1602,
      "filter_float_total_area:from": 90,
      "filter_float_total_area:to": 300,
    });

    await page.goto(`/filters/${filter.id}`);
    await expandSection(page, CATEGORY_SECTION);
    await expect(page.getByLabel(AREA_TO, { exact: true })).toHaveValue("300");
    await page.getByLabel(AREA_TO, { exact: true }).fill("");
    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    const [saved] = await listFilters(account);
    expect(saved?.params).toMatchObject({ "filter_float_total_area:from": 90 });
    expect(saved?.params).not.toHaveProperty("filter_float_total_area:to");
  });

  test("знятий чекбокс прибирає ключ, а не надсилає «ні»", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Без комісії", {
      category_id: 1602,
      filter_bool_commission: 1,
    });

    await page.goto(`/filters/${filter.id}`);
    await expandSection(page, CATEGORY_SECTION);
    const checkbox = page.getByRole("checkbox", { name: "Без комісії" });
    await expect(checkbox).toBeChecked();
    await checkbox.click();

    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // `=0` означало б «оголошення З комісією» — це інший фільтр, а не його
    // відсутність (§4.3.3 розвідки).
    const [saved] = await listFilters(account);
    expect(saved?.params).not.toHaveProperty("filter_bool_commission");
  });
});
