/**
 * Скріншоти аукціонного блоку в стані `found` — на **справжньому** лоті.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` та
 * `postgres` по іменах сервісів):
 *
 *   docker compose -f docker-compose.yml -f docker-compose.override.yml \
 *     -f docker-compose.e2e.yml run --rm e2e node screenshots/auction-report-shots.mjs
 *
 * Той самий жанр, що `vehicle-report-shots.mjs`: тестом не є й бути не має —
 * перевірки живуть у `test/auction-report.test.ts`, а тут потрібні картинки,
 * які людина подивиться очима.
 *
 * 🔴 **Лот цей скрипт НЕ засіває.** Він бере той, що вже лежить у
 * `auction_lots`, і будує оголошення під його VIN. У цьому весь сенс: до
 * задачі #941 таблиця була порожня, і знімок на засіяних даних показав би
 * розмітку, а не результат. Немає рядка — скрипт зупиняється з поясненням, а
 * не малює порожнечу, видану за `found`. Наповнити таблицю:
 *
 *   docker compose exec api python scripts/import_bidfax_lot.py --from-url <адреса>
 *
 * 🔴 **Нічого з `src/` сюди імпортувати не можна** (та сама засада, що в
 * `vehicle-report-shots.mjs`): скрипт запускає голий `node`, без завантажувача
 * Playwright, і безрозширений `import "./db"` падає з `ERR_MODULE_NOT_FOUND`.
 *
 * ⚠️ Скрипт **пише в базу** (користувача, оголошення, стеження) і не прибирає
 * за собою: це разовий прогін у dev-стеку, а не тест.
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { randomUUID } from "node:crypto";

import pg from "pg";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const apiURL = process.env.E2E_API_URL ?? "http://api:8000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PASSWORD = "e2e-correct-horse-battery";

const pool = new pg.Pool({
  host: process.env.POSTGRES_HOST ?? "postgres",
  port: Number(process.env.POSTGRES_PORT ?? 5432),
  user: process.env.POSTGRES_USER ?? "olx",
  password: process.env.POSTGRES_PASSWORD ?? "olx",
  database: process.env.POSTGRES_DB ?? "olx_monitor",
  max: 2,
});

let counter = 0;
const nextOlxId = () =>
  Number(
    `${String(Date.now()).slice(-9)}${String(process.pid % 100).padStart(2, "0")}${String((counter += 1) % 100).padStart(2, "0")}`,
  );

/** Користувач із підтвердженою поштою — саме так, як це робить `src/backend.ts`. */
async function createAccount() {
  const email = `auction-shots-${randomUUID()}@example.com`;
  const response = await fetch(`${apiURL}/auth/register`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ email, password: PASSWORD }),
  });
  if (!response.ok) {
    throw new Error(`реєстрація ${email}: ${response.status} ${await response.text()}`);
  }
  await pool.query("UPDATE users SET email_verified_at = now() WHERE email = $1", [email]);
  const { rows } = await pool.query("SELECT id FROM users WHERE email = $1", [email]);
  return { id: Number(rows[0].id), email, password: PASSWORD };
}

/** Оголошення про авто, видиме цьому користувачеві (видимість дає стеження). */
async function seedListing(userId, title, params, { price = null, currency = null } = {}) {
  const olxId = nextOlxId();
  const rows = Object.entries(params)
    .filter(([, value]) => value !== undefined)
    .map(([key, value]) => ({ key, value: String(value) }));
  const listing = await pool.query(
    `INSERT INTO listings (olx_id, url, title, price, currency, category_id, category_type, raw)
     VALUES ($1, $2, $3, $4, $5, 108, 'offer', $6::jsonb) RETURNING id`,
    [
      olxId,
      `https://www.olx.ua/d/uk/obyavlenie/auction-shots-${olxId}.html`,
      title,
      price,
      currency,
      JSON.stringify({ params: rows }),
    ],
  );
  const listingId = listing.rows[0].id;
  const watch = await pool.query(
    "INSERT INTO listing_watches (user_id, listing_id) VALUES ($1, $2) RETURNING id",
    [userId, listingId],
  );
  // ⚠️ Сповіщення тут не косметика: `/history/[listingId]` віддає 404, коли в
  // оголошення немає жодної події (`page.tsx`, `latest === undefined`), — і
  // без цього рядка знімати було б нічого.
  await pool.query(
    `INSERT INTO notifications (user_id, watch_id, listing_id, type, event_key,
                                delivery_status, sent_at, created_at)
     VALUES ($1, $2, $3, 'new_listing', '', 'sent', now(), now())`,
    [userId, watch.rows[0].id, listingId],
  );
  return Number(listingId);
}

async function login(page, email) {
  await page.goto("/login", { waitUntil: "load" });
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Пароль").fill(PASSWORD);
  await page.getByRole("button", { name: /Увійти/ }).click();
  // ⚠️ Чекаємо на **вміст**, а не на адресу. Вхід — це Server Action із
  // редиректом, і `waitForURL` на холодному `next dev` встигає перевірити
  // адресу до того, як екшен завершиться: вона ще `/login`, і очікування
  // висить усі свої хвилини на вже успішному вході. Розділ у sidebar
  // з'являється рівно тоді, коли ми справді всередині (контекст тут 1280px,
  // тобто ширина, на якій sidebar постійно відкритий).
  await page
    .getByRole("link", { name: "Історія" })
    .first()
    .waitFor({ state: "visible", timeout: 180_000 });
}

/** Перемкнути тему кнопкою в шапці — та сама послідовність, що в `theme-shots.mjs`. */
async function chooseTheme(page, choice) {
  const button = page.getByRole("button", { name: /^Тема:/ });
  await button.waitFor({ state: "visible" });
  for (let attempt = 0; attempt < 4; attempt += 1) {
    if ((await button.getAttribute("data-theme-choice")) === choice) return;
    await button.click();
    await page.waitForTimeout(200);
  }
  throw new Error(`не вдалося перемкнути тему на ${choice}`);
}

await mkdir(outDir, { recursive: true });

// ── Справжній лот із бази ───────────────────────────────────────────────────

const { rows: lots } = await pool.query(
  `SELECT vin, make, model, year, title_status, sale_price, currency
     FROM auction_lots
    ORDER BY fetched_at DESC
    LIMIT 1`,
);
if (lots.length === 0) {
  throw new Error(
    "у `auction_lots` порожньо — знімати нічого. Спершу імпортуйте лот:\n" +
      "  docker compose exec api python scripts/import_bidfax_lot.py --from-url <адреса лоту>",
  );
}
const lot = lots[0];
console.log(
  `лот із бази: VIN ${lot.vin} • ${lot.year ?? "?"} ${lot.make ?? ""} ${lot.model ?? ""} • ` +
    `${lot.sale_price ?? "?"} ${lot.currency ?? ""} • тайтл ${lot.title_status ?? "—"}`,
);

const account = await createAccount();

// Оголошення під VIN справжнього лоту — саме воно й дає стан `found`.
const listingId = await seedListing(
  account.id,
  `${lot.make ?? "Авто"} ${lot.model ?? ""} ${lot.year ?? ""}`.trim(),
  {
    vin_number: lot.vin,
    car_brand: lot.make ?? undefined,
    car_model: lot.model ?? undefined,
    motor_year: lot.year ?? undefined,
  },
  { price: 19500, currency: "USD" },
);

const browser = await chromium.launch();

try {
  for (const theme of ["light", "dark"]) {
    // Свіжий контекст на тему: вибір теми осідає в localStorage, і лишати
    // його між серіями означало б залежати від порядку кадрів.
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 1200 } });
    const page = await context.newPage();
    await login(page, account.email);
    await chooseTheme(page, theme);

    await page.goto(`/history/${listingId}`, { waitUntil: "networkidle" });

    const auction = page.locator("[data-testid='auction-report']");
    await auction.waitFor({ state: "visible", timeout: 60_000 });
    const status = await auction.getAttribute("data-status");
    if (status !== "found") {
      throw new Error(`очікували стан found, а панель показує ${status}`);
    }
    await page.waitForTimeout(400);

    // Кадр самого аукціонного блоку — предмет розмови саме він.
    await auction.screenshot({ path: `${outDir}auction-report-found-${theme}.png` });
    console.log(`знято: auction-report-found-${theme}`);

    // …і панель цілком, щоб було видно блок у контексті звіту про авто.
    const panel = page.locator("[data-testid='vehicle-report']");
    await panel.waitFor({ state: "visible", timeout: 60_000 });
    await panel.screenshot({ path: `${outDir}vehicle-report-auction-found-${theme}.png` });
    console.log(`знято: vehicle-report-auction-found-${theme}`);

    await context.close();
  }
} finally {
  await browser.close();
  await pool.end();
}
