/**
 * Скріншоти двофакторної автентифікації — для звіту, не для тестів.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` по
 * імені сервісу):
 *
 *   docker compose ... run --rm e2e node screenshots/mfa-shots.mjs
 *
 * Тестом це навмисно не є: поведінку перевіряє `tests/two-factor.spec.ts`, а
 * тут потрібні саме картинки, які людина подивиться очима — QR, коди
 * відновлення й екран другого кроку.
 *
 * ⚠️ Акаунт створюється **тут же**, а 2FA підключається через інтерфейс:
 * інакше кадр «екран підключення» неможливо зняти взагалі — секрет бекенд
 * віддає рівно один раз, у мить натискання «Підключити», і другого шансу
 * сфотографувати його немає.
 *
 * Роль застосунку-автентифікатора грає той самий `src/totp.ts`, що й у спеці.
 */

import { chromium } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { mkdir } from "node:fs/promises";

import { totp } from "../src/totp.ts";

// ⚠️ Із `src/` тягнемо **тільки** `totp.ts` — він самодостатній. `backend.ts`
// імпортує `./db` без розширення (Playwright таке дозволяє, голий Node — ні),
// тож підготовка акаунта тут своя, у три рядки. Так само зроблено в сусідніх
// скриптах цієї теки.
import pg from "pg";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const apiURL = process.env.E2E_API_URL ?? "http://api:8000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PASSWORD = "e2e-correct-horse-battery";
const EMAIL = `mfa-shots-${randomUUID().slice(0, 8)}@example.com`;

/** Секція налаштувань — та сама назва, що в `SettingsSection`. */
const SECTION = "Двофакторна автентифікація";

async function shot(page, name) {
  // Пауза перед кадром: анімації діалогів і поява QR інакше потрапляють у
  // напівпрозорому стані.
  await page.waitForTimeout(700);
  await page.screenshot({ path: `${outDir}${name}.png`, fullPage: true });
  console.log(`знято: ${name}`);
}

await mkdir(outDir, { recursive: true });

// Акаунт із **підтвердженою** поштою: без підтвердження бекенд не пускає до
// 2FA взагалі (`VerifiedUser` на всіх маршрутах `/me/mfa/*`), і замість QR у
// кадр потрапила б помилка. Підтверджуємо прямим UPDATE — рівно як
// `verifyAccountEmail()` у `src/db.ts`: ендпоінта «підтвердити за мене» немає
// й бути не повинно.
const registered = await fetch(`${apiURL}/auth/register`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ email: EMAIL, password: PASSWORD }),
});
if (!registered.ok) {
  throw new Error(`реєстрація не вдалася: ${registered.status} ${await registered.text()}`);
}

const database = new pg.Client({
  host: process.env.E2E_DB_HOST ?? "postgres",
  port: Number(process.env.E2E_DB_PORT ?? 5432),
  user: process.env.POSTGRES_USER ?? "olx",
  password: process.env.POSTGRES_PASSWORD ?? "olx",
  database: process.env.POSTGRES_DB ?? "olx",
});
await database.connect();
await database.query("UPDATE users SET email_verified_at = now() WHERE email = $1", [EMAIL]);
await database.end();

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
page.setDefaultTimeout(180_000);

try {
  // ── Вхід ───────────────────────────────────────────────────────────────
  await page.goto(`${baseURL}/login`, { waitUntil: "load" });
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Пароль", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Увійти" }).click();
  await page.waitForURL(/\/filters$/, { timeout: 180_000 });

  // ── 1. Розділ 2FA у налаштуваннях: стан «вимкнено» ─────────────────────
  await page.goto(`${baseURL}/settings`, { waitUntil: "load" });
  const section = page.getByRole("region", { name: SECTION });
  await section.getByRole("button", { name: "Підключити" }).waitFor();
  await shot(page, "mfa-1-settings-off");

  // ── 2. Екран підключення: QR і секрет ──────────────────────────────────
  await section.getByRole("button", { name: "Підключити" }).click();
  await section.getByTestId("totp-qr").waitFor({ state: "attached" });
  const secret = (await section.locator("code").first().innerText()).trim();
  await shot(page, "mfa-2-setup-qr");

  // ── 3. Коди відновлення — єдиний раз, коли вони видно ───────────────────
  await section.getByLabel("Код із застосунку").fill(totp(secret));
  await section.getByRole("button", { name: "Підтвердити й увімкнути" }).click();
  await section.getByText(/Збережіть коди зараз/).waitFor();
  await shot(page, "mfa-3-recovery-codes");

  // ── 4. Стан «увімкнено» з лічильником кодів ────────────────────────────
  await section.getByRole("button", { name: "Я зберіг коди" }).click();
  await section.getByText(/Кодів відновлення лишилося/).waitFor();
  await shot(page, "mfa-4-settings-on");

  // ── 5. Діалог вимкнення (з паролем) ────────────────────────────────────
  await section.getByRole("button", { name: "Вимкнути 2FA" }).click();
  await page.getByLabel("Пароль для вимкнення 2FA").waitFor();
  await shot(page, "mfa-5-disable-dialog");
  await page.getByRole("button", { name: "Скасувати" }).click();

  // ── 6. Другий крок входу: екран коду ───────────────────────────────────
  await page.getByRole("button", { name: "Вийти" }).click();
  await page.waitForURL(/\/login/, { timeout: 180_000 });
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Пароль", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Увійти" }).click();
  await page.waitForURL(/\/login\/mfa/, { timeout: 180_000 });
  await shot(page, "mfa-6-login-code");

  // ── 7. Той самий екран, перемкнутий на код відновлення ─────────────────
  await page.getByRole("button", { name: "Втратили доступ до застосунку?" }).click();
  await page.getByLabel("Код відновлення").waitFor();
  await shot(page, "mfa-7-login-recovery");

  console.log(`\nГотово. Акаунт для кадрів: ${EMAIL}`);
} finally {
  await browser.close();
}
