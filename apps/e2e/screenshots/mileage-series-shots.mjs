/**
 * Скріншоти ряду пробігу на сторінці історії оголошення.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` та
 * `postgres` по іменах сервісів):
 *
 *   docker compose -f docker-compose.yml -f docker-compose.override.yml \
 *     -f docker-compose.e2e.yml run --rm e2e node screenshots/mileage-series-shots.mjs
 *
 * Тестом це не є й бути не має: перевірки живуть у `tests/listing-mileage.spec.ts`,
 * а тут потрібні саме картинки. 🔴 **Головне, що можна перевірити лише оком, —
 * чи не читається ряд з однієї точки як «пробіг не змінювався».** Це не те саме,
 * що «ми не бачили, щоб він змінювався», і різницю між цими двома твердженнями
 * жоден `expect` не зважить.
 *
 * 🔴 **Нічого з `src/` сюди імпортувати не можна** (та сама засада, що в
 * `vehicle-report-shots.mjs`): скрипт запускає голий `node`, без завантажувача
 * Playwright, і безрозширений `import "./db"` падає з `ERR_MODULE_NOT_FOUND`.
 *
 * ⚠️ Скрипт **пише в базу** і не прибирає за собою: це разовий прогін у
 * dev-стеку, а не тест.
 *
 * ⚠️ Стану «пробігу немає» кадру немає й бути не може: блок у ньому зникає
 * цілком (`shouldRenderMileage`), тож знімати нема чого. Що він справді зник —
 * перевіряє `tests/listing-mileage.spec.ts`, а не картинка.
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
  const email = `shots-${randomUUID()}@example.com`;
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

/**
 * Авто-оголошення з рядом зліпків.
 *
 * `points` — список `[пробіг, скільки днів тому]` від найстарішого. Пробіг у
 * **тисячах** кілометрів, як його тримає `listing_snapshots.mileage_thou`.
 */
async function seedListingWithMileage(userId, title, points, { price, currency }) {
  const olxId = nextOlxId();
  const latest = points[points.length - 1][0];
  const listing = await pool.query(
    `INSERT INTO listings (olx_id, url, title, price, currency, category_id, category_type,
                           status, published_at, last_seen_at, raw)
     VALUES ($1, $2, $3, $4, $5, 108, 'offer', 'active', now() - interval '30 days', now(),
             $6::jsonb)
     RETURNING id`,
    [
      olxId,
      `https://www.olx.ua/d/uk/obyavlenie/shots-${olxId}.html`,
      title,
      price,
      currency,
      JSON.stringify({ params: [{ key: "motor_mileage_thou", value: `${latest} тис.км.` }] }),
    ],
  );
  const listingId = Number(listing.rows[0].id);

  for (const [thou, daysAgo] of points) {
    await pool.query(
      `INSERT INTO listing_snapshots (listing_id, captured_at, price, currency, title,
                                      description, status, mileage_thou)
       VALUES ($1, now() - ($2 || ' days')::interval, $3, $4, $5, null, 'active', $6)`,
      [listingId, String(daysAgo), price, currency, title, thou],
    );
  }

  const watch = await pool.query(
    "INSERT INTO listing_watches (user_id, listing_id) VALUES ($1, $2) RETURNING id",
    [userId, listingId],
  );
  // Подія на кожну точку: сторінка історії — це журнал подій, і без них у
  // ній не було б рядків, з яких збирається ряд.
  //
  // ⚠️ `event_key` мусить бути різним: `notifications` унікальні по
  // `(watch_id, listing_id, type, event_key)`, і з порожнім ключем друга
  // точка впала б на `uq_notifications_watch_event`.
  for (const [thou, daysAgo] of points) {
    await pool.query(
      `INSERT INTO notifications (user_id, watch_id, listing_id, type, event_key,
                                  delivery_status, sent_at, created_at)
       VALUES ($1, $2, $3, 'content_change', $4, 'sent',
               now() - ($5 || ' days')::interval, now() - ($5 || ' days')::interval)`,
      [userId, watch.rows[0].id, listingId, `mileage:${thou}`, String(daysAgo)],
    );
  }
  return listingId;
}

async function login(page, email) {
  await page.goto("/login", { waitUntil: "load" });
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Пароль").fill(PASSWORD);
  await page.getByRole("button", { name: /Увійти/ }).click();
  // Щедрий таймаут: `next dev` збирає маршрут при першому зверненні.
  await page.waitForURL(/\/(filters|watches)/, { timeout: 180_000 });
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

const account = await createAccount();

// ── Стани ───────────────────────────────────────────────────────────────────

// 1. 🔴 Одна точка — стан **усіх** наявних оголошень одразу після релізу, бо
//    заднім числом ряд не відновлюється. Головний кадр серії: саме на ньому
//    видно, чи каже блок «відстежуємо з …», а не «не змінювався».
const singlePoint = await seedListingWithMileage(account.id, "Skoda Octavia 2012", [[190, 3]], {
  price: 7000,
  currency: "USD",
});

// 2. Пробіг, що впав, — те, заради чого ряд і ведеться. Дивимося очима, чи
//    підсвітка читається як «вартий уваги факт», а не як вирок продавцеві.
const drop = await seedListingWithMileage(
  account.id,
  "BMW 320d 2011, універсал",
  [
    [258, 20],
    [216, 2],
  ],
  { price: 9000, currency: "USD" },
);

// 3. Звичайне зростання — контрольний кадр: підсвітки бути не має, інакше
//    вона знеціниться саме там, де потрібна.
const growth = await seedListingWithMileage(
  account.id,
  "Toyota Camry 2016",
  [
    [102, 25],
    [108, 12],
    [115, 1],
  ],
  { price: 16500, currency: "USD" },
);

const SHOTS = [
  { name: "single-point", listingId: singlePoint },
  { name: "drop", listingId: drop },
  { name: "growth", listingId: growth },
];

const browser = await chromium.launch();

try {
  for (const theme of ["light", "dark"]) {
    // Свіжий контекст на тему: вибір теми осідає в localStorage, і лишати
    // його між серіями означало б залежати від порядку кадрів.
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 1000 } });
    const page = await context.newPage();
    await login(page, account.email);
    await chooseTheme(page, theme);

    for (const { name, listingId } of SHOTS) {
      await page.goto(`/history/${listingId}`, { waitUntil: "networkidle" });
      const block = page.getByRole("region", { name: "Пробіг" });
      await block.waitFor({ state: "visible", timeout: 60_000 });
      await page.waitForTimeout(300);
      await block.screenshot({ path: `${outDir}mileage-series-${name}-${theme}.png` });
      console.log(`знято: mileage-series-${name}-${theme}`);

      // Ще й сторінка цілком: ряд має стояти в розкладці там, де його шукають,
      // — а це видно лише на всій сторінці, не на вирізаному блоці.
      await page.screenshot({ path: `${outDir}mileage-page-${name}-${theme}.png`, fullPage: true });
      console.log(`знято: mileage-page-${name}-${theme}`);
    }

    await context.close();
  }
} finally {
  await browser.close();
  await pool.end();
}

console.log(`готово: ${outDir}`);
