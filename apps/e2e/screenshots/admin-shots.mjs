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
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const apiURL = process.env.E2E_API_URL ?? "http://api:8000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PASSWORD = process.env.SHOT_PASSWORD ?? "Str0ngPass!234";
const ADMIN_EMAIL = process.env.ADMIN_EMAIL ?? "admin-shot@example.com";

/** Завести звичайного користувача через API — без `src/backend.ts` (див. докстрінг). */
async function createPlainUser() {
  const email = `shot-plain-${Date.now()}@example.com`;
  const response = await fetch(`${apiURL}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password: PASSWORD }),
  });
  if (!response.ok) {
    throw new Error(`реєстрація ${email} не вдалася: ${response.status} ${await response.text()}`);
  }
  return email;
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
  const body = await response.json().catch(() => ({}));
  if (body?.mfa_required) {
    if (!totpSecret) {
      throw new Error(`${email}: потрібен код 2FA, але секрет не передано`);
    }
    const second = await context.request.post(`${baseURL}/api/auth/login/mfa`, {
      data: { code: totp(totpSecret) },
    });
    if (!second.ok()) {
      throw new Error(`другий крок ${email}: ${second.status()} ${await second.text()}`);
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

// 1. Адміністратор без 2FA — той самий екран, у який після деплою впирається
//    наявний суперадмін. Заради нього бекенд і завів окремий код відмови.
await signIn(context, ADMIN_EMAIL);
const adminPage = await context.newPage();
await adminPage.goto(`${baseURL}/admin`, { waitUntil: "load" });
await shoot(adminPage, "01-admin-mfa-required");

// 2. Налаштування, куди веде кнопка з того екрана: 2FA підключається тут, і
//    маршрут не захований за адмінським гейтом — замкненого кола немає.
await adminPage.goto(`${baseURL}/settings`, { waitUntil: "load" });
await shoot(adminPage, "02-settings-two-factor");
await adminPage.close();

// 3. Звичайний користувач: у шапці немає натяку на адмінку, а сама адреса
//    віддає «сторінку не знайдено» — не «немає прав».
const plainContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
await signIn(plainContext, await createPlainUser());
const plainPage = await plainContext.newPage();
await plainPage.goto(`${baseURL}/filters`, { waitUntil: "load" });
await shoot(plainPage, "03-plain-header-no-admin-link");
await plainPage.goto(`${baseURL}/admin`, { waitUntil: "load" });
await shoot(plainPage, "04-plain-admin-not-found");

await plainContext.close();
await context.close();
await browser.close();
