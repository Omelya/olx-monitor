import { createAccount } from "../src/backend";
import { expect, test } from "../src/fixtures";
import { nextTotp, totp } from "../src/totp";

/**
 * Двофакторна автентифікація: підключення в налаштуваннях і вхід із кодом.
 *
 * 🔴 **Головний тест файлу — «увімкнути, вийти, увійти з кодом».** Усе інше
 * тут можна перевірити дешевше, а цей сценарій не можна: він єдиний доводить,
 * що дві половини задачі (розділ у налаштуваннях і другий крок входу) стикуються
 * — тобто що секрет, який фронтенд показав у QR, справді той, який бекенд
 * потім спитає. Розійдись вони — обидві половини поодинці лишалися б зеленими.
 *
 * ⚠️ **Роль застосунку-автентифікатора грає `src/totp.ts`.** Секрет тест бере
 * зі сторінки — з того самого поля, з якого його переписала б людина без
 * камери, — і рахує код сам. Це не обхід інтерфейсу: прочитати QR-картинку
 * тест не може, а секрет поруч із нею існує рівно для цього випадку.
 *
 * ⚠️ **Гонки з Server Action.** Підтвердження коду й вимикання 2FA — це Server
 * Action-и, тож будь-який `reload`/`goto` до їхньої відповіді скасував би їх
 * разом зі сторінкою (див. `serverAction()` у `src/ui.ts`). Тут навігації
 * після дії немає взагалі: усе, що треба перевірити, з'являється на тій самій
 * сторінці, а чекаємо ми на видимий наслідок, а не на таймаут.
 */

/** Секція налаштувань — та сама назва, що в `SettingsSection`. */
const SECTION = "Двофакторна автентифікація";

/**
 * Увійти формою й **дочекатися, поки вхід справді завершився**.
 *
 * 🔴 Останній рядок тут не косметика. Клік по «Увійти» лише запускає запит;
 * редірект у застосунок робить уже відповідь. `page.goto("/settings")` одразу
 * після кліку встигає піти раніше — і тоді воротар, який ще не бачить куки,
 * відправляє назад на `/login`, а тест падає значно пізніше й зовсім в іншому
 * місці («немає кнопки Підключити»), тобто там, де шукати нічого. Саме на
 * цьому спіткнулися два тести цієї спеки в першому прогоні.
 */
async function signInWithForm(
  page: import("@playwright/test").Page,
  email: string,
  password: string,
): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Пароль", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Увійти" }).click();
  await expect(page).toHaveURL(/\/filters$/);
}

/**
 * Підключити 2FA через інтерфейс і повернути секрет із кодами відновлення.
 *
 * Саме через інтерфейс, а не запитом: підключення — це те, що ця спека й
 * перевіряє, і робити його повз форму означало б не перевіряти нічого.
 */
async function enableTwoFactor(
  page: import("@playwright/test").Page,
): Promise<{ secret: string; codes: string[]; usedCode: string }> {
  const section = page.getByRole("region", { name: SECTION });

  await section.getByRole("button", { name: "Підключити" }).click();

  // Секрет лежить поруч із QR — для тих, у кого не працює камера. Тест
  // читає його звідти ж.
  const secret = (await section.locator("code").first().innerText()).trim();
  expect(secret, "секрет має бути непорожнім base32").toMatch(/^[A-Z2-7]+$/);

  // QR намальовано фронтендом — перевіряємо, що він узагалі є. За `data-testid`,
  // а не «якийсь svg у секції»: іконки lucide на цьому ж екрані теж є `svg` з
  // `path` усередині.
  await expect(section.getByTestId("totp-qr")).toBeAttached();

  const usedCode = totp(secret);
  await section.getByLabel("Код із застосунку").fill(usedCode);
  await section.getByRole("button", { name: "Підтвердити й увімкнути" }).click();

  // Коди відновлення показуються рівно один раз — саме тут.
  await expect(section.getByText(/Збережіть коди зараз/)).toBeVisible();
  // Саме зі списку кодів: поруч є ще нумерований список кроків підключення.
  const codes = await section.getByTestId("recovery-codes").locator("li").allInnerTexts();

  return { secret, codes: codes.map((code) => code.trim()), usedCode };
}

test.describe("Двофакторна автентифікація", () => {
  test("🔴 увімкнути в налаштуваннях, вийти й увійти з кодом", async ({
    page,
  }) => {
    // Свій акаунт, а не фікстура `signedIn`: тест міняє йому спосіб входу, і
    // ділити такого користувача з іншим тестом не можна.
    const account = await createAccount("mfa-login");

    await signInWithForm(page, account.email, account.password);
    await page.goto("/settings");
    const { secret, codes, usedCode } = await enableTwoFactor(page);
    expect(codes.length, "коди відновлення мають бути").toBeGreaterThan(0);

    const section = page.getByRole("region", { name: SECTION });
    await section.getByRole("button", { name: "Я зберіг коди" }).click();
    await expect(section.getByText(/Кодів відновлення лишилося/)).toBeVisible();

    await page.getByRole("button", { name: "Вийти" }).click();
    await expect(page).toHaveURL(/\/login/);

    // Пароль сам більше не пускає: замість застосунку — екран другого кроку.
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/login\/mfa$/);
    await expect(page.getByRole("heading", { name: "Підтвердіть, що це ви" })).toBeVisible();

    // 🔴 Код **наступного** вікна: тим, яким підтверджували підключення, увійти
    // не можна — він уже витрачений (захист від повторного використання).
    await page.getByLabel("Код із застосунку").fill(nextTotp(secret, usedCode));
    await page.getByRole("button", { name: "Підтвердити" }).click();

    await expect(page).toHaveURL(/\/filters$/);
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();
  });

  test("код відновлення теж пускає — і згорає після використання", async ({ page }) => {
    const account = await createAccount("mfa-recovery");

    await signInWithForm(page, account.email, account.password);
    await page.goto("/settings");
    const { codes } = await enableTwoFactor(page);
    const [firstCode] = codes;
    expect(firstCode, "потрібен хоча б один код відновлення").toBeTruthy();

    await page
      .getByRole("region", { name: SECTION })
      .getByRole("button", { name: "Я зберіг коди" })
      .click();

    await page.getByRole("button", { name: "Вийти" }).click();
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/login\/mfa$/);

    // Перемикання на код відновлення — це те, чим людина рятується, коли
    // телефон загубився.
    await page.getByRole("button", { name: "Втратили доступ до застосунку?" }).click();
    await page.getByLabel("Код відновлення").fill(firstCode!);
    await page.getByRole("button", { name: "Підтвердити" }).click();
    await expect(page).toHaveURL(/\/filters$/);

    // Лічильник на сторінці налаштувань зменшився — код справді витрачено.
    await page.goto("/settings");
    // Число лежить в окремому `<b>` усередині абзацу, тому звіряємо текст
    // самого абзацу, а не шукаємо голе число по сторінці: `getByText("9")`
    // влучив би у що завгодно.
    await expect(
      page.getByRole("region", { name: SECTION }).getByText(/Кодів відновлення лишилося/),
    ).toHaveText(`Кодів відновлення лишилося: ${codes.length - 1}`);
  });

  test("невірний код не пускає й лишає на екрані другого кроку", async ({ page }) => {
    const account = await createAccount("mfa-wrong");

    await signInWithForm(page, account.email, account.password);
    await page.goto("/settings");
    await enableTwoFactor(page);
    await page
      .getByRole("region", { name: SECTION })
      .getByRole("button", { name: "Я зберіг коди" })
      .click();

    await page.getByRole("button", { name: "Вийти" }).click();
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/login\/mfa$/);

    await page.getByLabel("Код із застосунку").fill("000000");
    await page.getByRole("button", { name: "Підтвердити" }).click();

    // 🔴 Найдорожче твердження тесту: у застосунок не пустило. Челендж-токен
    // проходить перевірку воротаря (підпис і строк у нього справжні), тож
    // покладений не в ту куку він пустив би людину сюди без коду взагалі.
    await expect(page).toHaveURL(/\/login\/mfa$/);
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeHidden();
  });

  test("без челенджа екран коду не показується — веде на форму входу", async ({
    signedIn: page,
  }) => {
    // Людина в сесії: воротар мусить відкинути її з гостьового маршруту.
    await page.goto("/login/mfa");
    await expect(page).toHaveURL(/\/filters$/);
  });

  test("гість без челенджа на /login/mfa потрапляє на форму входу", async ({ page }) => {
    await page.goto("/login/mfa");

    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("button", { name: "Увійти" })).toBeVisible();
  });

  test("вимкнення просить пароль і повертає звичайний вхід", async ({ page }) => {
    const account = await createAccount("mfa-disable");

    await signInWithForm(page, account.email, account.password);
    await page.goto("/settings");
    await enableTwoFactor(page);

    const section = page.getByRole("region", { name: SECTION });
    await section.getByRole("button", { name: "Я зберіг коди" }).click();
    await section.getByRole("button", { name: "Вимкнути 2FA" }).click();

    // Підпис саме такий, а не «Поточний пароль»: на цій сторінці той підпис
    // уже належить формі зміни пароля (див. коментар у `two-factor.tsx`).
    await page.getByLabel("Пароль для вимкнення 2FA").fill(account.password);
    await page.getByRole("button", { name: "Так, вимкнути" }).click();

    // Розділ повернувся у стан «вимкнено».
    await expect(section.getByRole("button", { name: "Підключити" })).toBeVisible();

    // І головне — вхід знову однокроковий.
    await page.getByRole("button", { name: "Вийти" }).click();
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Пароль", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Увійти" }).click();
    await expect(page).toHaveURL(/\/filters$/);
  });

  test("розділ у налаштуваннях є, і за замовчуванням 2FA вимкнена", async ({
    signedIn: page,
  }) => {
    await page.goto("/settings");

    const section = page.getByRole("region", { name: SECTION });
    await expect(section.getByRole("heading", { name: SECTION })).toBeVisible();
    await expect(section.getByRole("button", { name: "Підключити" })).toBeVisible();
  });
});
