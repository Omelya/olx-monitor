import { createFilter } from "../src/backend";
import { expect, test } from "../src/fixtures";

/**
 * Стислий опис фільтра на картці списку — четверта поверхня фільтра, поруч зі
 * схемою (`FilterParams`), мапінгом в OLX (`app/olx/params.py`) і формою.
 *
 * Перевіряється не «щось намалювалося», а два правила, і обидва ламаються тихо:
 *
 * 1. **Категорійні мультизначення показуються людськими назвами.** У `params`
 *    лежать сирі ключі й id (`filter_enum_mobile_phone_manufacturer: ["2065",
 *    "2075"]`), і без довідника картка показала б саме їх. Назви беруться з
 *    `/dictionaries/categories/{id}/filters` як `label_uk ?? label` — по
 *    **одному** запиту на категорію, а не на картку.
 * 2. **Довідник не має права зупинити список.** Фільтри категорії приходять з
 *    OLX, снімок покриває 15 категорій із 2202, і 503 тут — не аварія, а
 *    очікуваний стан. Немає назв — картка деградує до ключа й id, але лишається
 *    на місці: список важливіший за красу ярлика.
 *
 * 3. **Категорія, область, місто й район показуються назвами, а не `#id`.**
 *    Те саме правило, що й для категорійних фільтрів, але про інші довідники:
 *    дерево категорій і гео. І та сама деградація — `#id`, коли назви взятися
 *    нізвідки.
 *
 * Категорія 85 («Смартфони») є в снімку, тож назви приїжджають без живого OLX.
 * Категорія поза снімком дає рівно протилежний стан — і саме тому вона тут.
 *
 * Гео так само справжнє: кеш e2e наповнює `apps/api/scripts/seed_e2e_dictionaries.py`
 * містами трьох областей, і Київ (268) у Київській області (25) — єдине місто,
 * у якого в снімку є ще й райони. Область 24 (Вінницька) засіяна навмисно без
 * міст із районами, а міста поза цими трьома областями не засіяні взагалі —
 * на них і перевіряється деградація.
 */

/** Марка телефону — російською: `label_uk` для цього рядка порожній (§4.3.5). */
const BRAND = "Марка телефона";

/**
 * Категорії немає ні в снімку (15 із 2202), ні в кеші, а ходу в живий OLX з
 * e2e-стека немає — тобто назвам узятися нізвідки. Це і є «довідник лежить».
 */
const CATEGORY_WITHOUT_SNAPSHOT = 1147;

/** «Продаж будинків» — категорія з дерева в снімку, тож назва приїжджає завжди. */
const HOUSES_CATEGORY = 1602;

/** Київська область і Київ — засіяні `seed_e2e_dictionaries.py` (`_CITIES[25]`). */
const KYIV_REGION = 25;
const KYIV_CITY = 268;

/** Голосіївський — перший район Києва у снімку `geo.json`. */
const HOLOSIIVSKYI_DISTRICT = 1;

/**
 * Вінниця (область 24) — місто справжнє й теж засіяне, але **не** в довіднику
 * Київщини. Фільтр «область 25 + це місто» дає рівно стан «назви немає».
 */
const CITY_OUTSIDE_DICTIONARY = 6;

test.describe("Стислий опис фільтра у списку", () => {
  test("категорійний мультивибір показується назвами, а не ключами й id", async ({
    signedIn: page,
    account,
  }) => {
    await createFilter(account, "Apple або Google, iOS", {
      category_id: 85,
      city_id: 268,
      price_to: 30000,
      currency: "UAH",
      state: ["new", "used"],
      filter_enum_mobile_phone_manufacturer: ["2065", "2075"],
      filter_enum_operating_system: ["2"],
    });

    await page.goto("/filters");
    const card = page.getByRole("listitem").filter({ hasText: "Apple або Google" }).first();
    await expect(card).toBeVisible();

    // Ярлик обрізається за шириною, тож текст читаємо цілком з `title` — саме
    // там лежить те, що людина побачить наведенням.
    const brand = card.getByTitle(new RegExp(`^${BRAND}:`));
    await expect(brand).toHaveAttribute("title", `${BRAND}: Apple, Google`);

    // `label_uk` там, де він є («Операционная система» → «Операційна система»).
    await expect(card.getByTitle(/^Операційна система:/)).toHaveAttribute(
      "title",
      "Операційна система: iOS",
    );

    // Ні сирих ключів, ні id — заради цього все й робилося.
    await expect(card).not.toContainText("filter_enum_");
    await expect(card).not.toContainText("2065");

    // Те, що вже вміла картка, лишилося на місці (стан — словами, #475).
    await expect(card).toContainText("нові, вживані");

    await page.screenshot({ path: "screenshots/filter-summary-labels.png", fullPage: true });
  });

  test("довідник недоступний — картка деградує до ключа, але список живий", async ({
    signedIn: page,
    account,
  }) => {
    await createFilter(account, "Категорія без довідника", {
      category_id: CATEGORY_WITHOUT_SNAPSHOT,
      filter_enum_mobile_phone_manufacturer: ["2065", "2075"],
    });

    await page.goto("/filters");

    // Головне: сторінка не впала й не показала помилку замість списку.
    const card = page.getByRole("listitem").filter({ hasText: "Категорія без довідника" }).first();
    await expect(card).toBeVisible();
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    // Назв узятися нізвідки, тож лишається сире ім'я OLX і id — гірше за
    // переклад, але краще, ніж змовчати про задане звуження. Обрізаний ярлик
    // мусить лишатися впізнаваним: і ключ, і значення видно в `title`.
    await expect(card.getByTitle(/^filter_enum_mobile_phone_manufacturer:/)).toHaveAttribute(
      "title",
      "filter_enum_mobile_phone_manufacturer: 2065, 2075",
    );

    await page.screenshot({ path: "screenshots/filter-summary-no-dictionary.png", fullPage: true });
  });

  test("категорія, область, місто й район показуються назвами, а не #id", async ({
    signedIn: page,
    account,
  }) => {
    // Усе гео тут — із засіяного кешу: область 25 і місто 268 лежать у
    // `_CITIES` сід-скрипта, а район 1 — у снімку `geo.json` для Києва.
    await createFilter(account, "Будинок на Голосієві", {
      category_id: HOUSES_CATEGORY,
      region_id: KYIV_REGION,
      city_id: KYIV_CITY,
      district_id: HOLOSIIVSKYI_DISTRICT,
    });

    await page.goto("/filters");
    const card = page.getByRole("listitem").filter({ hasText: "Будинок на Голосієві" }).first();
    await expect(card).toBeVisible();

    // Повний текст ярлика читаємо з `title` — його ж бачить людина наведенням,
    // і він не залежить від того, де саме обрізався рядок.
    await expect(card.getByTitle(/^категорія:/)).toHaveAttribute(
      "title",
      "категорія: Продаж будинків",
    );
    await expect(card.getByTitle(/^регіон:/)).toHaveAttribute("title", "регіон: Київська область");
    await expect(card.getByTitle(/^місто:/)).toHaveAttribute("title", "місто: Київ");
    // Район раніше не показувався взагалі — задане звуження, про яке картка
    // мовчала.
    await expect(card.getByTitle(/^район:/)).toHaveAttribute("title", "район: Голосіївський");

    // Заради цього все й робилося: жодного сирого ідентифікатора на картці.
    await expect(card).not.toContainText(`#${HOUSES_CATEGORY}`);
    await expect(card).not.toContainText(`#${KYIV_CITY}`);

    await page.screenshot({
      path: "screenshots/filter-summary-location-names.png",
      fullPage: true,
    });
  });

  test("міста немає в довіднику — ярлик деградує до #id, решта назв на місці", async ({
    signedIn: page,
    account,
  }) => {
    // Область засіяна (25 → назва буде), а місто взяте з незасіяної області,
    // тож у довіднику Київщини його немає. Це рівно той стан, що й «довідник
    // міст не приїхав»: назви взятися нізвідки.
    await createFilter(account, "Місто поза довідником", {
      region_id: KYIV_REGION,
      city_id: CITY_OUTSIDE_DICTIONARY,
    });

    await page.goto("/filters");
    const card = page.getByRole("listitem").filter({ hasText: "Місто поза довідником" }).first();
    await expect(card).toBeVisible();

    // Область назвою — довідник областей є в снімку й завжди приїжджає.
    await expect(card.getByTitle(/^регіон:/)).toHaveAttribute("title", "регіон: Київська область");
    // А місто — ідентифікатором: гірше за назву, але краще, ніж змовчати про
    // задане звуження. Порожнім чи зниклим ярлик бути не має права.
    await expect(card.getByTitle(/^місто:/)).toHaveAttribute(
      "title",
      `місто: #${CITY_OUTSIDE_DICTIONARY}`,
    );

    await page.screenshot({
      path: "screenshots/filter-summary-city-fallback.png",
      fullPage: true,
    });
  });

  test("місто без області лишається #id — довідник міст питається лише за областю", async ({
    signedIn: page,
    account,
  }) => {
    // Свідомий компроміс, а не недогляд: `/dictionaries/regions/{id}/cities`
    // параметризований областю, точкового «дай місто за id» в OLX немає, а
    // обхід усіх 25 областей заради одного імені — 25 запитів у чужий продакшн
    // на кожен рендер списку. Деталі — у докстрінгу `filterLocationNames`.
    await createFilter(account, "Місто без області", { city_id: KYIV_CITY });

    await page.goto("/filters");
    const card = page.getByRole("listitem").filter({ hasText: "Місто без області" }).first();
    await expect(card).toBeVisible();

    await expect(card.getByTitle(/^місто:/)).toHaveAttribute("title", `місто: #${KYIV_CITY}`);
    // Сторінка при цьому жива, а не в стані помилки.
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();
  });
});
