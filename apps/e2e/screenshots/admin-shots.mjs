/**
 * Скріншоти адмінки — для звіту, не для тестів.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` та
 * `api` по іменах сервісів):
 *
 *   docker compose ... run --rm e2e node screenshots/admin-shots.mjs
 *
 * Тестом це навмисно не є: межу доступу перевіряє `tests/admin-access.spec.ts`,
 * а тут потрібні саме картинки, які людина подивиться очима.
 *
 * 🔴 **`src/backend.ts` сюди не імпортується — і не може.** Той модуль тягне
 * `./db` без розширення, а голий `node` (без завантажувача Playwright) на
 * такому імпорті падає з `ERR_MODULE_NOT_FOUND`. Тому користувачі тут
 * заводяться власним `fetch` до API — коду небагато, а скрипт лишається
 * запускним просто через `node`.
 *
 * ⚠️ **Ролі й підтвердження пошти цей скрипт не роздає.** Обидві речі живуть
 * поза HTTP: роль виставляє `scripts/grant_role.py` в контейнері `api`,
 * підтвердження пошти — `UPDATE` у базі. Скрипт очікує, що адміністратор уже
 * підготовлений, і бере його пошту з `ADMIN_EMAIL`.
 *
 * ⚠️ **Дані для знімків заводить сам скрипт.** Розділи «про людей» на порожній
 * базі виглядають однаково порожньо, а показати треба саме заповнений екран:
 * тому перед зйомкою тут реєструються кілька звичайних користувачів, а над
 * одним із них адміністратор робить справжні дії через UI — щоб у журналі
 * з'явилися справжні записи, а не намальовані.
 */

import { chromium } from "@playwright/test";
import { createHmac } from "node:crypto";
import { mkdir } from "node:fs/promises";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const apiURL = process.env.E2E_API_URL ?? "http://api:8000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PASSWORD = process.env.SHOT_PASSWORD ?? "Str0ngPass!234";
const ADMIN_EMAIL = process.env.ADMIN_EMAIL ?? "admin-shot@example.com";
/** Секрет 2FA підготовленого адміністратора. Порожній — знімаємо лише екран-гейт. */
const ADMIN_TOTP_SECRET = process.env.ADMIN_TOTP_SECRET ?? "";
/**
 * Адміністратор БЕЗ 2FA — окремий акаунт заради екрана-гейта.
 *
 * Другий акаунт, а не той самий: увімкнену 2FA не можна «тимчасово
 * вимкнути» для картинки, не зламавши перший знімок, а обидва стани
 * потрібні одночасно.
 */
const GATE_EMAIL = process.env.GATE_EMAIL ?? "";

/**
 * Завести звичайного користувача через API — без `src/backend.ts`
 * (див. докстрінг). Повертає і пошту, і `id`: перелік користувачів шукають за
 * поштою, а картку відкривають за id.
 */
async function createPlainUser(prefix = "shot-plain") {
  const email = `${prefix}-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;
  const response = await fetch(`${apiURL}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password: PASSWORD }),
  });
  if (!response.ok) {
    throw new Error(`реєстрація ${email} не вдалася: ${response.status} ${await response.text()}`);
  }
  const { id } = await response.json();
  return { id, email };
}

/**
 * Покласти в контекст ті самі httpOnly-куки, що поставила б форма входу.
 *
 * Через `/api/auth/login` фронтенду, а не напряму в API: куки має виставити
 * саме той, хто це робить у застосунку, інакше вони приїхали б не з тими
 * прапорцями й на іншому домені.
 */
async function signIn(context, email, totpSecret) {
  const response = await context.request.post(`${baseURL}/api/auth/login`, {
    data: { email, password: PASSWORD },
  });
  if (!response.ok()) {
    throw new Error(`вхід ${email} не вдався: ${response.status()} ${await response.text()}`);
  }
  // Друга форма відповіді логіна: замість токенів приїхав челендж 2FA. Для
  // адміністратора це нормальний шлях — без другого фактора адмінка все одно
  // не відкриється, тож скрипт грає роль застосунку-автентифікатора.
  //
  // ⚠️ Розпізнається за `code`, а не за статусом: Route Handler віддає челендж
  // із **HTTP 200** і тілом `{ ok: false, code: "mfa_required" }`, тож
  // `response.ok()` тут правда, і перевірка статусу цей стан не побачила б.
  const body = await response.json().catch(() => ({}));
  if (body?.code === "mfa_required") {
    if (!totpSecret) {
      throw new Error(`${email}: потрібен код 2FA, але секрет не передано`);
    }
    const second = await context.request.post(`${baseURL}/api/auth/login/mfa`, {
      data: { code: totp(totpSecret) },
    });
    const secondBody = await second.json().catch(() => ({}));
    // Тут теж не досить статусу: невірний код приїхав би 401, але й «ok: false»
    // з 200 цілком можливий. Мовчазна невдача коштувала б знімка сторінки
    // входу замість дашборда — саме так і сталося в першому прогоні.
    if (!second.ok() || secondBody?.ok !== true) {
      throw new Error(`другий крок ${email}: ${second.status()} ${JSON.stringify(secondBody)}`);
    }
  }
}

/** TOTP (RFC 6238) — рівно стільки, скільки треба, щоб зіграти автентифікатор. */
function totp(secret) {
  const padded = secret.toUpperCase().replace(/=+$/, "");
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = 0;
  let value = 0;
  const bytes = [];
  for (const character of padded) {
    value = (value << 5) | alphabet.indexOf(character);
    bits += 5;
    if (bits >= 8) {
      bytes.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 1000 / 30)));
  const mac = createHmac("sha1", Buffer.from(bytes)).update(counter).digest();
  const offset = mac[mac.length - 1] & 0x0f;
  const code = mac.readUInt32BE(offset) & 0x7fffffff;
  return String(code % 1_000_000).padStart(6, "0");
}

async function shoot(page, name) {
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${outDir}${name}.png`, fullPage: true });
  console.log(`${name}: ${page.url()}`);
}

await mkdir(outDir, { recursive: true });

const browser = await chromium.launch();

// Ширина під адмінку: каркас там `max-w-6xl`, і на вужчому екрані ряди метрик
// складаються в одну колонку — на картинці це виглядало б не так, як бачить
// людина за робочим монітором.
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });

// 1. Дашборд навантаження — головний екран задачі. Адміністратор із
//    увімкненою 2FA, тобто той стан, у якому адмінкою й користуються.
await signIn(context, ADMIN_EMAIL, ADMIN_TOTP_SECRET);
const adminPage = await context.newPage();
await adminPage.goto(`${baseURL}/admin`, { waitUntil: "load" });
await shoot(adminPage, "01-dashboard-24h");

// 2. Те саме вікном в одну годину — перемикач працює через `?window_hours=`,
//    тож картинка доводить і те, що адреса несе стан.
await adminPage.goto(`${baseURL}/admin?window_hours=1`, { waitUntil: "load" });
await shoot(adminPage, "02-dashboard-1h");

// ── Розділи «про людей» ───────────────────────────────────────────────
//
// Дані заводимо самі: на порожній базі всі чотири екрани виглядають однаково
// порожньо, а показати треба заповнені. Кілька акаунтів для переліку і один —
// «підопічний», над яким адміністратор зробить справжні дії.
const shotUsers = [];
for (let index = 0; index < 4; index += 1) {
  shotUsers.push(await createPlainUser("shot-user"));
}
const [subject] = shotUsers;

// 3. Перелік користувачів: таблиця з агрегатами, фільтри й пошук в адресі.
await adminPage.goto(`${baseURL}/admin/users`, { waitUntil: "load" });
await shoot(adminPage, "03-users-list");

// 4. Той самий перелік, звужений фільтром, — стан живе в `?role=&plan=`.
await adminPage.goto(`${baseURL}/admin/users?plan=free&activity=active`, { waitUntil: "load" });
await shoot(adminPage, "04-users-list-filtered");

// 5. Картка користувача: агрегати, стан акаунта, дії й історія над ним.
await adminPage.goto(`${baseURL}/admin/users/${subject.id}`, { waitUntil: "load" });
await shoot(adminPage, "05-user-card");

// 6. Діалог із причиною — головна взаємодія задачі. Кнопка підтвердження
//    заблокована, доки причини немає: вимогу видно ДО натискання.
await adminPage.getByRole("button", { name: "Заблокувати" }).click();
await adminPage.getByRole("alertdialog").waitFor();
await shoot(adminPage, "06-block-dialog-empty-reason");

// 7. Той самий діалог із заповненою причиною — кнопка ожила.
await adminPage
  .getByRole("alertdialog")
  .getByLabel("Причина")
  .fill("Спам у зверненнях до підтримки, звернення #1841");
await shoot(adminPage, "07-block-dialog-filled-reason");

// Доводимо дію до кінця: без справжніх записів журнал і картка лишилися б
// порожніми, а саме вони — предмет наступних знімків.
await adminPage.getByRole("alertdialog").getByRole("button", { name: "Заблокувати" }).click();
await adminPage.waitForTimeout(2500);
await shoot(adminPage, "08-user-card-blocked");

// 8. Діалог видачі ролі — його бачить лише суперадмін, і причина тут теж
//    обов'язкова.
await adminPage.getByRole("button", { name: "Змінити роль" }).click();
await adminPage.getByRole("alertdialog").waitFor();
// Вибір ролі — це `<fieldset><legend>`, тобто радіогрупа, а не поле з
// підписом: чекаємо саме на неї.
await adminPage.getByRole("alertdialog").getByRole("radio", { name: "Модератор" }).waitFor();
await shoot(adminPage, "09-role-dialog");
await adminPage.keyboard.press("Escape");
await adminPage.waitForTimeout(300);

// Ще одна дія, щоб у журналі було не самé блокування: зміна полиці
// (причина тут необов'язкова — асиметрія навмисна).
const second = shotUsers[1];
await adminPage.goto(`${baseURL}/admin/users/${second.id}`, { waitUntil: "load" });
await adminPage.getByRole("button", { name: "Змінити полицю" }).click();
await adminPage.getByRole("alertdialog").waitFor();
await adminPage.getByRole("alertdialog").getByRole("radio", { name: "Платна" }).check();
await adminPage
  .getByRole("alertdialog")
  .getByLabel(/Причина/)
  .fill("Компенсація за інцидент, звернення #1902");
await adminPage.getByRole("alertdialog").getByRole("button", { name: "Виставити" }).click();
await adminPage.waitForTimeout(2500);

// 9. Журнал: справжні записи від щойно зроблених дій, «було → стало»
//    підписами, а не сирим JSON.
await adminPage.goto(`${baseURL}/admin/audit`, { waitUntil: "load" });
await shoot(adminPage, "10-audit-log");

// 10. Підозрілі: скор із розгорнутими підставами й обидва застереження.
await adminPage.goto(`${baseURL}/admin/suspicious`, { waitUntil: "load" });
await shoot(adminPage, "11-suspicious");

await adminPage.close();

// 4. Адміністратор **без** 2FA — той самий екран, у який після деплою
//    впирається наявний суперадмін. Заради нього бекенд і завів окремий код
//    відмови, і показувати його як голу помилку не можна.
if (GATE_EMAIL) {
  const gateContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await signIn(gateContext, GATE_EMAIL);
  const gatePage = await gateContext.newPage();
  await gatePage.goto(`${baseURL}/admin`, { waitUntil: "load" });
  await shoot(gatePage, "12-admin-mfa-required");
  await gateContext.close();
}

// 5. Звичайний користувач: у шапці немає натяку на адмінку, а сама адреса
//    віддає «сторінку не знайдено» — не «немає прав».
const plainContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
await signIn(plainContext, (await createPlainUser()).email);
const plainPage = await plainContext.newPage();
await plainPage.goto(`${baseURL}/filters`, { waitUntil: "load" });
await shoot(plainPage, "13-plain-header-no-admin-link");
await plainPage.goto(`${baseURL}/admin`, { waitUntil: "load" });
await shoot(plainPage, "14-plain-admin-not-found");

await plainContext.close();
await context.close();
await browser.close();
