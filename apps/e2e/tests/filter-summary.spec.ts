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
 * Категорія 85 («Смартфони») є в снімку, тож назви приїжджають без живого OLX.
 * Категорія поза снімком дає рівно протилежний стан — і саме тому вона тут.
 */

/** Марка телефону — російською: `label_uk` для цього рядка порожній (§4.3.5). */
const BRAND = "Марка телефона";

/**
 * Категорії немає ні в снімку (15 із 2202), ні в кеші, а ходу в живий OLX з
 * e2e-стека немає — тобто назвам узятися нізвідки. Це і є «довідник лежить».
 */
const CATEGORY_WITHOUT_SNAPSHOT = 1147;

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
});
