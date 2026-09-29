import { createFilter } from "../src/backend";
import { seedNotificationRow } from "../src/db";
import { expect, test } from "../src/fixtures";

/**
 * Ряд пробігу на сторінці історії оголошення.
 *
 * 🔴 **Головне, що перевіряє цей файл, — чесність про одну точку.** Зліпок
 * почав тримати пробіг лише з міграції `b8e2d4a71f39`, тож відновити ряд заднім
 * числом нема з чого: для кожного оголошення, відомого до релізу, точка буде
 * рівно одна. Блок мусить сказати «відстежуємо з …», а не мовчки намалювати
 * плаский ряд, який читається як «пробіг не змінювався». Це різні твердження,
 * і друге ми підтвердити не можемо.
 *
 * ⚠️ Друге — **блоку немає там, де пробігу немає**. Заголовок «Пробіг» над
 * порожнечею в оголошенні про камеру це рівно та сама скарга, що закрила
 * задача #1055.
 *
 * Зліпки сіються прямо в базу (`src/db.ts`): штатно їх пише воркер, коли OLX
 * справді віддав змінений пробіг, і чекати на це в тесті означало б залежати
 * від чужого продакшну.
 */

test.describe("Історія: ряд пробігу", () => {
  test("дві точки показують, як пробіг змінювався", async ({ signedIn: page, account }) => {
    const filter = await createFilter(account, "Авто з пробігом");
    const seeded = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Daewoo Lanos 2007",
      price: 3500,
      currency: "USD",
      mileageAtNotification: 261,
      previousVersion: { mileage: 258 },
    });

    await page.goto(`/history/${seeded.listingId}`);

    const mileage = page.getByRole("region", { name: "Пробіг" });
    await expect(mileage).toBeVisible();
    // Обидві точки ряду названі числом, а не лише останньою величиною.
    // Шукаємо саме в переліку точок: те саме число є ще й у підсумковому
    // реченні над ним, і без цього звуження локатор був би неоднозначним.
    const points = mileage.getByRole("listitem");
    await expect(points.filter({ hasText: "258 тис. км" })).toHaveCount(1);
    await expect(points.filter({ hasText: "261 тис. км" })).toHaveCount(1);
  });

  test("одна точка каже «відстежуємо з», а не «не змінювався»", async ({
    signedIn: page,
    account,
  }) => {
    // 🔴 Стан усіх наявних оголошень одразу після релізу — див. докстрінг файла.
    const filter = await createFilter(account, "Авто з однією точкою");
    const seeded = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Skoda Octavia 2012",
      price: 7000,
      currency: "USD",
      mileageAtNotification: 190,
    });

    await page.goto(`/history/${seeded.listingId}`);

    const mileage = page.getByRole("region", { name: "Пробіг" });
    await expect(mileage).toBeVisible();
    await expect(mileage.getByRole("listitem")).toHaveCount(1);
    await expect(mileage.getByRole("listitem").first()).toContainText("190 тис. км");
    await expect(mileage.getByText(/Відстежуємо з/)).toBeVisible();
    // Жодного твердження про відсутність змін: ми їх не спостерігали.
    await expect(mileage.getByText(/не змінювався/)).toHaveCount(0);
  });

  test("пробіг, що впав, підсвічується — але без звинувачень", async ({
    signedIn: page,
    account,
  }) => {
    // Те, заради чого ряд і ведеться. Показуємо факт; висновок — людині.
    //
    // ⚠️ Назва фільтра навмисно нейтральна: вона друкується в картці події, і
    // «Скручений одометр» у ній зробив би сторожі нижче вічно червоними —
    // вони шукають ці слова по всій сторінці, а не лише в блоці пробігу.
    const filter = await createFilter(account, "Авто з падінням пробігу");
    const seeded = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "BMW 320d 2011",
      price: 9000,
      currency: "USD",
      mileageAtNotification: 216,
      previousVersion: { mileage: 258 },
    });

    await page.goto(`/history/${seeded.listingId}`);

    const mileage = page.getByRole("region", { name: "Пробіг" });
    await expect(mileage.getByText("Був нижчим, ніж раніше")).toBeVisible();
    await expect(page.getByText(/скручен/i)).toHaveCount(0);
    await expect(page.getByText(/шахра/i)).toHaveCount(0);
  });

  test("без пробігу блок не з'являється зовсім", async ({ signedIn: page, account }) => {
    // ⚠️ Порожній заголовок «Пробіг» під камерою — та сама скарга, що #1055.
    const filter = await createFilter(account, "Не авто");
    const seeded = await seedNotificationRow({
      userId: account.id,
      filterId: filter.id,
      title: "Sony A7 IV",
      price: 60000,
      currency: "UAH",
      previousVersion: { title: "Сонька а7" },
    });

    await page.goto(`/history/${seeded.listingId}`);

    // Сторінка відкрилася — блоку немає саме тому, що казати нема чого.
    // `first()`: назва є і в заголовку сторінки, і в картці події.
    await expect(page.getByRole("link", { name: "Sony A7 IV" }).first()).toBeVisible();
    await expect(page.getByRole("region", { name: "Пробіг" })).toHaveCount(0);
  });
});
