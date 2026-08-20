import { createFilter } from "../src/backend";
import { seedFilterListing } from "../src/db";
import { expect, test } from "../src/fixtures";

/**
 * Стрічка оголошень фільтра: навігація, підвантаження й порожній стан.
 *
 * Збіги кладуться прямо в базу (`seedFilterListing`) — і це той самий свідомий
 * виняток, що й в історії сповіщень. Штатно `filter_matches` наповнює воркер,
 * коли фільтр справді знайшов оголошення в OLX; дочекатися цього в тесті
 * означало б і стукати в чужий продакшн, і залежати від того, що там зараз
 * продають. Кожен тест сіє **свої** рядки під свого користувача.
 *
 * Розмір порції — 20 (`LISTINGS_PAGE_SIZE`), тож «більше за сторінку» тут
 * означає 21+ рядок. Це найдорожчий сів у наборі, тому він робиться один раз
 * і рівно там, де перевіряється саме пагінація.
 */

/** Скільки оголошень в одній порції — те саме число, що в бекенді й у фронтенді. */
const PAGE_SIZE = 20;

/** Картка оголошення — елемент списку із заголовком (чипси зведення заголовків не мають). */
function cards(page: import("@playwright/test").Page) {
  return page.getByRole("listitem").filter({ has: page.getByRole("heading") });
}

test.describe("Стрічка фільтра: навігація", () => {
  test("клік на назву веде у стрічку, а олівець — у форму", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Фільтр зі стрічкою", { query: "ноутбук" });
    await seedFilterListing({
      filterId: filter.id,
      title: "Ноутбук у стрічці",
      price: 15000,
      currency: "UAH",
    });

    await page.goto("/filters");

    // `exact`: aria-label олівця («Редагувати фільтр «Фільтр зі стрічкою»»)
    // містить ту саму назву, а пошук за роллю порівнює підрядок.
    await page.getByRole("link", { name: "Фільтр зі стрічкою", exact: true }).click();

    await expect(page).toHaveURL(`/filters/${filter.id}/listings`);
    await expect(
      page.getByRole("heading", { name: "Фільтр зі стрічкою", level: 1, exact: true }),
    ).toBeVisible();
    // Стрічка показує знайдене оголошення посиланням на сам OLX.
    await expect(page.getByRole("link", { name: "Ноутбук у стрічці" })).toBeVisible();
    await expect(page.getByText("15 000 грн")).toBeVisible();

    // Олівець із того ж рядка веде у форму редагування, а не у стрічку.
    await page.goto("/filters");
    await page.getByRole("link", { name: "Редагувати фільтр «Фільтр зі стрічкою»" }).click();
    await expect(page).toHaveURL(`/filters/${filter.id}`);
    await expect(page.getByLabel("Назва фільтра")).toHaveValue("Фільтр зі стрічкою");
  });

  test("зі стрічки видно умови фільтра й дорогу до редагування", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Фільтр з умовами", {
      query: "велосипед",
      price_to: 8000,
      currency: "UAH",
    });
    await seedFilterListing({ filterId: filter.id, title: "Велосипед", price: 7000 });

    await page.goto(`/filters/${filter.id}/listings`);

    // Зведення параметрів — щоб було видно, чия це стрічка й чому тут ці рядки.
    // Ярлик, а не будь-який текст: заголовок оголошення «Велосипед» — теж
    // збіг за підрядком, і голий `getByText` знайшов би обидва.
    const summary = page.getByRole("listitem").filter({ hasText: "запит:" });
    await expect(summary).toContainText("велосипед");
    await expect(page.getByText("до 8 000 UAH")).toBeVisible();

    await page.getByRole("link", { name: "Редагувати фільтр «Фільтр з умовами»" }).click();
    await expect(page).toHaveURL(`/filters/${filter.id}`);
  });

  test("знятий з продажу помічений, активний — ні", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Різні стани");
    await seedFilterListing({
      filterId: filter.id,
      title: "Ще продається",
      price: 1000,
      currency: "UAH",
      status: "active",
      ageSeconds: 20,
    });
    await seedFilterListing({
      filterId: filter.id,
      title: "Уже зняли",
      price: 2000,
      currency: "UAH",
      status: "removed",
      ageSeconds: 10,
    });

    await page.goto(`/filters/${filter.id}/listings`);

    const removed = cards(page).filter({ hasText: "Уже зняли" });
    await expect(removed.getByText("Видалено")).toBeVisible();
    // Активне оголошення позначки не отримує — інакше вона була б на кожному рядку.
    const active = cards(page).filter({ hasText: "Ще продається" });
    await expect(active.getByText("Видалено")).toBeHidden();
  });
});

test.describe("Стрічка фільтра: підвантаження", () => {
  test("друга порція доїжджає без дублів і закінчується кінцем стрічки", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Довга стрічка");
    const total = PAGE_SIZE + 3;
    // Послідовно, а не Promise.all: `ageSeconds` задає порядок, і послідовний
    // сів робить його передбачуваним незалежно від планувальника.
    for (let index = 0; index < total; index += 1) {
      await seedFilterListing({
        filterId: filter.id,
        title: `Оголошення ${String(index).padStart(2, "0")}`,
        price: 1000 + index,
        currency: "UAH",
        // Найсвіжіше згори: нульовий індекс має бути найстарішим.
        ageSeconds: total - index,
      });
    }

    await page.goto(`/filters/${filter.id}/listings`);

    // Перша порція — рівно сторінка, і найсвіжіше згори.
    await expect(cards(page)).toHaveCount(PAGE_SIZE);
    await expect(cards(page).first()).toContainText(`Оголошення ${String(total - 1)}`);

    const loadMore = page.getByRole("button", { name: "Завантажити ще" });
    await expect(loadMore).toBeVisible();
    await loadMore.click();

    // Друга порція дописалася до першої, а не замінила її.
    await expect(cards(page)).toHaveCount(total);
    // Головне: жодного дубля. Заголовки унікальні, тож рахуємо їх множиною.
    const titles = await cards(page).getByRole("heading").allInnerTexts();
    expect(new Set(titles).size).toBe(total);
    // І найстаріше оголошення таки доїхало.
    await expect(cards(page).last()).toContainText("Оголошення 00");

    // Кінець стрічки: кнопки більше немає, натомість сказано, що це все.
    await expect(page.getByRole("button", { name: "Завантажити ще" })).toBeHidden();
    await expect(page.getByText("Це все, що знайшов цей фільтр.")).toBeVisible();
  });

  test("стрічка коротша за порцію — одразу кінець, без кнопки", async ({
    signedIn: page,
    account,
  }) => {
    const filter = await createFilter(account, "Коротка стрічка");
    await seedFilterListing({ filterId: filter.id, title: "Єдине оголошення", price: 500 });

    await page.goto(`/filters/${filter.id}/listings`);

    await expect(cards(page)).toHaveCount(1);
    await expect(page.getByRole("button", { name: "Завантажити ще" })).toBeHidden();
    await expect(page.getByText("Це все, що знайшов цей фільтр.")).toBeVisible();
  });
});

test.describe("Стрічка фільтра: порожній стан", () => {
  test("фільтр без знахідок пояснює, що це норма", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Порожній фільтр");

    await page.goto(`/filters/${filter.id}/listings`);

    // Саме підказка, а не екран помилки: щойно створений фільтр ще нічого не
    // знайшов, і перший прохід воркера навмисно мовчить.
    await expect(page.getByRole("heading", { name: "Ще нічого не знайшов" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Змінити умови пошуку" })).toBeVisible();
    // Саме панелі помилки тут бути не має. Порожній `getByRole("alert")` не
    // годиться: Next тримає на сторінці власний анонсер маршрутів із тією ж
    // роллю (те саме застереження, що і в `isolation.spec.ts`).
    await expect(
      page.getByRole("alert").filter({ hasText: "Не вдалося завантажити" }),
    ).toBeHidden();
  });

  test("вимкнений фільтр каже, що не шукає", async ({ signedIn: page, account }) => {
    const filter = await createFilter(
      account,
      "Вимкнений фільтр",
      { query: "e2e" },
      {
        is_active: false,
      },
    );

    await page.goto(`/filters/${filter.id}/listings`);

    await expect(page.getByRole("heading", { name: "Ще нічого не знайшов" })).toBeVisible();
    await expect(page.getByText(/Фільтр вимкнено/)).toBeVisible();
  });
});
