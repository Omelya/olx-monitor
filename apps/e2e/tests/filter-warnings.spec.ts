import { createFilter, listFilters } from "../src/backend";
import { dropDictionaryValue, resetDictionary } from "../src/dictionary-cache";
import { expect, test } from "../src/fixtures";
import { expandSection } from "../src/ui";

/**
 * «OLX прибрав значення, яке вже лежить у збереженому фільтрі».
 *
 * Бекенд рахує це на кожне читання й віддає `FilterRead.warnings` з
 * машиночитним `reason: "value_gone"` — фільтр при цьому **приймається**, а
 * `params` не чіпаються (чому саме так: `app/services/filter_values.py`).
 * Тут перевіряється те, що з цього бачить людина, і дві речі, які ламаються
 * мовчки:
 *
 * 1. **попередження видно** — і людським текстом, а не сирим `value_gone`;
 * 2. **пастки немає** — фільтр із таким попередженням можна перейменувати, і
 *    `params` при цьому не міняються самі собою.
 *
 * Друге — регресія на реальну пастку: `PUT` звіряв усі значення, що приїхали в
 * запиті, а форма надсилає `params` цілком. Тобто людина, яка змінила лише
 * назву, отримувала 422 про поле, якого не чіпала, і без жодного шляху вперед.
 *
 * **Як відтворюється.** Фільтр зберігається з валідним значенням, після чого
 * значення прибирається з кешу довідника в Redis (`src/dictionary-cache.ts`) —
 * бекенд бачить рівно те, що побачив би назавтра після зміни в OLX. Кеш
 * повертається в `afterEach`: підміна не має переживати тест.
 *
 * Категорія 1602 «Продаж будинків», фільтр «Опалення» — той самий приклад, на
 * якому написані тести бекенда (`apps/api/tests/test_filter_values.py`).
 */

const HOUSES = 1602;
const HEATING = "filter_enum_heating";
/** «Твердопаливне» — його ж прибираємо з довідника. */
const GONE_VALUE = "solid_fuel";

test.describe("Попередження про зникле значення фільтра", () => {
  // ⚠️ Тільки послідовно. Усі тести файлу підмінюють **один і той самий** ключ
  // у Redis (довідник категорії 1602) і повертають його в `afterEach`. Поки
  // воркер був один, це було безпечно за побудовою; з `E2E_WORKERS > 1` два
  // таких тести їдуть паралельно, і `afterEach` одного відновлює довідник
  // рівно тоді, коли інший розраховує на прибране значення, — падає той, що
  // не винен. Решта файлів від цього не страждає, тож глушити паралельність
  // глобально не треба.
  test.describe.configure({ mode: "serial" });

  test.beforeEach(async ({ signedIn: page }) => {
    // Довідник має бути в кеші, перш ніж із нього щось прибирати: наповнює
    // його сама форма, коли показує поля категорії.
    await page.goto("/filters/new");
  });

  test.afterEach(async () => {
    await resetDictionary(HOUSES);
  });

  test("попередження показується людським текстом, а не сирим value_gone", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Будинок з твердопаливним", {
      category_id: HOUSES,
      [HEATING]: [GONE_VALUE],
    });
    expect(await dropDictionaryValue(HOUSES, HEATING, GONE_VALUE)).toBe(true);

    await page.goto(`/filters/${filter.id}`);
    const warning = page.getByTestId("filter-warnings");
    await expect(warning).toBeVisible();

    // Три речі, які текст мусить сказати: що зникло, що це означає, що робити.
    await expect(warning).toContainText("Твердопаливне", { useInnerText: true });
    await expect(warning).toContainText("Опалення", { useInnerText: true });
    await expect(warning).toContainText(/нічого не знайде/, { useInnerText: true });
    // Машинна мова лишається в API — на екрані її бути не має.
    await expect(warning).not.toContainText("value_gone", { useInnerText: true });
    await expect(warning).not.toContainText(GONE_VALUE, { useInnerText: true });

    // І в самому полі теж: зникле значення не входить у `values` довідника, тож
    // без окремого варіанта контрол показував би сире `solid_fuel`. Поле живе
    // у згорнутій секції категорійних фільтрів — розгортаємо, як зробила б
    // людина, що прийшла полагодити фільтр за підказкою з попередження.
    await expandSection(page, "Фільтри категорії");
    // Обране в мультиселекті — чип поруч з інпутом, а не текст самого інпута.
    // Шукаємо саме в секції: те саме слово стоїть і в попередженні вище, і
    // пошук по всій сторінці влучав би в нього, а не в чип.
    const heating = page
      .locator('[data-slot="accordion-item"]')
      .filter({ has: page.getByRole("button", { name: /^Фільтри категорії/ }) });
    await expect(heating.getByText(/Твердопаливне/).first()).toBeVisible();
    await expect(page.getByLabel("Опалення", { exact: true })).not.toContainText(GONE_VALUE);

    await page.screenshot({ path: "screenshots/filter-warning-form.png", fullPage: true });
  });

  test("у списку фільтр позначений, а не мовчить", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Будинок з твердопаливним", {
      category_id: HOUSES,
      [HEATING]: [GONE_VALUE],
    });
    expect(await dropDictionaryValue(HOUSES, HEATING, GONE_VALUE)).toBe(true);

    await page.goto("/filters");
    const card = page.getByRole("listitem").filter({ hasText: "Будинок з твердопаливним" });
    await expect(card.getByRole("link", { name: /умова застаріла/ })).toBeVisible();
    await page.screenshot({ path: "screenshots/filter-warning-list.png", fullPage: true });

    // Позначка веде саме в форму — там попередження розписане повністю.
    await card.getByRole("link", { name: /умова застаріла/ }).click();
    await expect(page).toHaveURL(new RegExp(`/filters/${filter.id}$`));
    await expect(page.getByTestId("filter-warnings")).toBeVisible();
  });

  test("фільтр із попередженням можна перейменувати, і params не міняються самі", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Старе ім'я", {
      category_id: HOUSES,
      [HEATING]: [GONE_VALUE],
      // Параметр поза формою — щоб видно було, що не міняється взагалі нічого.
      owner_type: "private",
    });
    expect(await dropDictionaryValue(HOUSES, HEATING, GONE_VALUE)).toBe(true);

    await page.goto(`/filters/${filter.id}`);
    await expect(page.getByTestId("filter-warnings")).toBeVisible();

    await page.getByLabel("Назва фільтра").fill("Нове ім'я");
    await page.getByRole("button", { name: "Зберегти зміни" }).click();

    // Ось вона, пастка: до правки тут був би 422 про поле, якого людина не
    // чіпала, і форма лишалася б на місці.
    await expect(page).toHaveURL(/\/filters$/);

    const [saved] = await listFilters(account);
    expect(saved?.name).toBe("Нове ім'я");
    // Головне: значення лишилося рівно там, де було. Тихо викинути його
    // означало б розширити чужу підписку.
    expect(saved?.params).toMatchObject({
      category_id: HOUSES,
      [HEATING]: [GONE_VALUE],
      owner_type: "private",
    });
  });

  test("«Прибрати умову» — свідомий вибір людини, а не автовиправлення", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Будинок з твердопаливним", {
      category_id: HOUSES,
      [HEATING]: [GONE_VALUE],
    });
    expect(await dropDictionaryValue(HOUSES, HEATING, GONE_VALUE)).toBe(true);

    await page.goto(`/filters/${filter.id}`);
    await page.getByRole("button", { name: "Прибрати умову" }).click();

    // Кнопка чистить поле форми — у БД поки що нічого не змінилося.
    const beforeSave = await listFilters(account);
    expect(beforeSave[0]?.params).toHaveProperty(HEATING);
    await page.screenshot({ path: "screenshots/filter-warning-cleared.png", fullPage: true });

    await page.getByRole("button", { name: "Зберегти зміни" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    const [saved] = await listFilters(account);
    expect(saved?.params).not.toHaveProperty(HEATING);
    expect(saved?.warnings).toEqual([]);

    await page.goto(`/filters/${filter.id}`);
    await expect(page.getByTestId("filter-warnings")).toHaveCount(0);
  });
});
