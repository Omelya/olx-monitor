import { listChannels } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { serverAction } from "../src/ui";

/**
 * Канал «вебхук» у вебі: підключення, секрет, перевірка, від'єднання.
 *
 * Сама схема адреси вже перевірена юніт-тестом
 * (`apps/web/test/webhook-channel-schema.test.ts`, 12 перевірок: https, фрагмент,
 * нормалізація). Тут навмисно не повторюється жодна з них — тут перевіряється
 * те, чого юніт-тест не бачить: **контракт форми з API**.
 *
 * 🔴 Дві речі, заради яких цей файл існує.
 *
 * 1. **Секрет видно рівно один раз.** API віддає його тільки у відповіді на
 *    `POST /channels/webhook` (`WebhookChannelCreated`), і жоден інший маршрут
 *    його не покаже — `GET /channels` віддає саму лише `webhook_url`. Форма, яка
 *    після успіху одразу зробила б `router.refresh()`, стерла б єдину копію
 *    секрету з екрана, і людина втратила б його назавжди — без жодної помилки.
 * 2. **422 про адресу лягає під поле, а не в банер.** Бекенд віддає ці помилки
 *    зі своїм кодом і **без** `details[].field` (`app/core/errors.py`), тобто
 *    `fieldErrors` порожній. Форма мусить сама покласти повідомлення на поле —
 *    інакше при єдиному полі на екрані людина читала б безадресне «щось не так».
 *    Перевіряється саме прив'язка, через `aria-describedby`, а не текст.
 */

const URL_FIELD = "Адреса приймача";

test.describe("Канал «вебхук»", () => {
  /**
   * Round-trip: набране у формі → API → назад на сторінку карткою.
   *
   * Перевіряється і те, що адреса доїхала до бази **тією самою**: у формі є
   * нормалізація (обрізання фрагмента), і зайвий крок у ній зіпсував би саме
   * той рядок, який людина порівнює зі своїм приймачем.
   */
  test("адреса доїжджає до API, а секрет показується один раз", async ({
    signedIn: page,
    account,
  }) => {
    await page.goto("/channels");

    const url = `https://webhook.example.com/hooks/${account.id}`;
    await page.getByLabel(URL_FIELD).fill(url);

    // 🔴 Очікування — **до** кліка: інакше екшен може завершитися раніше, ніж
    // ми почнемо слухати, і `waitForResponse` чекатиме наступного, якого не буде.
    const connected = serverAction(page);
    await page.getByRole("button", { name: "Підключити вебхук" }).click();
    await connected;

    // Секрет — на екрані, і це єдиний раз, коли його видно.
    const secret = page.getByTestId("webhook-secret");
    await expect(secret).toBeVisible();
    const value = (await secret.innerText()).trim();
    expect(value.length).toBeGreaterThan(10);
    await expect(page.getByRole("button", { name: "Скопіювати секрет" })).toBeVisible();
    await page.screenshot({ path: "screenshots/webhook-secret.png", fullPage: true });

    // У базі — рівно та адреса, яку набрали.
    const channels = await listChannels(account);
    const webhook = channels.find((channel) => channel.type === "webhook");
    expect(webhook?.webhook_url).toBe(url);
    expect(webhook?.is_active).toBe(true);

    // «Готово» ховає секрет і показує підключений канал карткою.
    await page.getByRole("button", { name: "Готово, я зберіг" }).click();
    await expect(page.getByRole("heading", { name: "Вебхук" })).toBeVisible();
    await expect(page.getByText(url)).toBeVisible();
    // Секрет зник — і більше не з'явиться ніде.
    await expect(secret).toBeHidden();
    await page.screenshot({ path: "screenshots/webhook-card.png", fullPage: true });

    // Перезавантаження нічого не воскрешає: `GET /channels` секрету не має.
    await page.reload();
    await expect(page.getByText(url)).toBeVisible();
    await expect(page.getByTestId("webhook-secret")).toHaveCount(0);
  });

  /**
   * Адреса у внутрішню мережу — відмова бекенду під полем.
   *
   * Саме цей випадок клієнт перевірити не може в принципі: чи приватний хост,
   * видно лише з DNS. Тому схема форми його пропускає, запит іде, і 422
   * `webhook_url_private_host` має опинитися під полем — а не в банері.
   */
  test("приватна адреса: 422 з API лягає під поле, а не в банер", async ({ signedIn: page }) => {
    await page.goto("/channels");

    await page.getByLabel(URL_FIELD).fill("https://192.168.0.10/hook");

    const rejected = serverAction(page);
    await page.getByRole("button", { name: "Підключити вебхук" }).click();
    await rejected;

    // Прив'язка до поля, а не сам текст: текст належить бекенду й може
    // змінитися, а от адресність повідомлення — це і є те, що тут стережуть.
    // Тому в шаблоні лише те, без чого повідомлення втратило б сенс, — сам
    // відхилений хост. Причину бекенд дописує свою («це приватна мережа»), і
    // прибивати її дослівно означало б ламати тест на кожному її редагуванні.
    await expect(page.getByLabel(URL_FIELD)).toHaveAccessibleDescription(/192\.168\.0\.10/);
    // Поле позначене як невалідне — помилка не просто лежить поруч у тексті.
    await expect(page.getByLabel(URL_FIELD)).toHaveAttribute("aria-invalid", "true");
    await page.screenshot({ path: "screenshots/webhook-private-host.png", fullPage: true });

    // Форма лишилася на місці — виправляти є що, і є де.
    await expect(page.getByRole("button", { name: "Підключити вебхук" })).toBeVisible();
    await expect(page.getByTestId("webhook-secret")).toHaveCount(0);
  });

  /**
   * Помилка, видима з самого рядка, до API не їде взагалі.
   *
   * `http://` бекенд теж відхилив би, але питати про це мережу — марний оберт:
   * відповідь відома заздалегідь. Перевіряється, що форма спинила відправку
   * сама й показала це під полем.
   */
  test("http відсікається у формі, без запиту до API", async ({ signedIn: page, account }) => {
    await page.goto("/channels");

    await page.getByLabel(URL_FIELD).fill("http://example.com/hook");
    await page.getByRole("button", { name: "Підключити вебхук" }).click();

    await expect(page.getByLabel(URL_FIELD)).toHaveAccessibleDescription(/має починатися з https/);
    // Каналу не з'явилося: запиту не було.
    expect(await listChannels(account)).toHaveLength(0);
  });

  /**
   * Від'єднання: канал зникає зі сторінки й з API.
   *
   * Створюється канал через ту саму форму, а не в обхід через API: від'єднати
   * треба саме те, що людина щойно підключила, — і заразом видно, що після
   * «Готово» на сторінці справді жива картка з робочими кнопками.
   */
  test("від'єднання прибирає канал зі сторінки й з API", async ({ signedIn: page, account }) => {
    await page.goto("/channels");

    const url = `https://webhook.example.com/gone/${account.id}`;
    await page.getByLabel(URL_FIELD).fill(url);

    const connected = serverAction(page);
    await page.getByRole("button", { name: "Підключити вебхук" }).click();
    await connected;
    await page.getByRole("button", { name: "Готово, я зберіг" }).click();

    await expect(page.getByText(url)).toBeVisible();
    // Кнопка перевірки — на місці: канал підтримує `POST /channels/{id}/test`
    // так само, як пошта й Telegram.
    await expect(
      page.getByRole("button", { name: "Надіслати тестовий запит на вебхук" }),
    ).toBeVisible();

    // Тригер, а не кнопка в діалозі: доки діалог закритий, збіг рівно один, а
    // після відкриття та сама назва була б уже у двох місцях.
    await page.getByRole("button", { name: "Від'єднати", exact: true }).click();
    // Підтвердження в діалозі — від'єднання незворотне: секрет ми забуваємо.
    const disconnected = serverAction(page);
    await page.getByRole("alertdialog").getByRole("button", { name: "Від'єднати" }).click();
    await disconnected;

    await expect(page.getByText(url)).toBeHidden();
    expect(await listChannels(account)).toHaveLength(0);
  });
});
