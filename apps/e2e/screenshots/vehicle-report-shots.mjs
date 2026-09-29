/**
 * Скріншоти панелі «Дані про авто» — названі стани у двох темах.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` та
 * `postgres` по іменах сервісів):
 *
 *   docker compose -f docker-compose.yml -f docker-compose.override.yml \
 *     -f docker-compose.e2e.yml run --rm e2e node screenshots/vehicle-report-shots.mjs
 *
 * Тестом це не є й бути не має: перевірки живуть у `tests/vehicle-report.spec.ts`,
 * а тут потрібні саме картинки, які людина подивиться очима. Судити про те, чи
 * порожній стан не читається як помилка, можна лише оком.
 *
 * 🔴 **Нічого з `src/` сюди імпортувати не можна** (та сама засада, що в
 * `admin-shots.mjs`): скрипт запускає голий `node`, без завантажувача
 * Playwright, і безрозширений `import "./db"` падає з `ERR_MODULE_NOT_FOUND`.
 * Тому реєстрація йде звичайним `fetch`, а засівання — власним клієнтом `pg`.
 *
 * ⚠️ Скрипт **пише в базу** (оголошення, реєстри й мітку знімка розшуку) і не
 * прибирає за собою: це разовий прогін у dev-стеку, а не тест.
 *
 * ⚠️ Із задачі #1055 у `found` вміст складений за замовчуванням, тому кадри йдуть
 * **парами**: `-collapsed` (як людина бачить панель одразу) і `-expanded` (після
 * кліку). Судити, чи згорнутий заголовок дає зрозуміти, чи варто клацати, можна
 * лише оком — а це і є та єдина причина, заради якої цей скрипт існує.
 *
 * ⚠️ `not_a_vehicle` кадру не має й мати не може: з тієї ж задачі панелі в цьому
 * стані немає взагалі, тож знімати нема чого. Що вона справді зникла — перевіряє
 * `tests/vehicle-report.spec.ts`, а не картинка.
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

/** VIN потрібної довжини й без заборонених літер (I, O, Q). */
const vinFor = (prefix) =>
  `${prefix}${randomUUID().replace(/[^0-9]/g, "")}`.slice(0, 17).padEnd(17, "0").toUpperCase();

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
      `https://www.olx.ua/d/uk/obyavlenie/shots-${olxId}.html`,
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
  await pool.query(
    `INSERT INTO notifications (user_id, watch_id, listing_id, type, event_key,
                                delivery_status, sent_at, created_at)
     VALUES ($1, $2, $3, 'new_listing', '', 'sent', now(), now())`,
    [userId, watch.rows[0].id, listingId],
  );
  return Number(listingId);
}

async function seedRegistrations(actions) {
  for (const a of actions) {
    const year = Number(a.registeredOn.slice(0, 4));
    await pool.query(
      `INSERT INTO vehicle_registrations (vin, registered_on, oper_code, brand, model, make_year,
                                          color, body, fuel, capacity, source_year)
       VALUES ($1, $2::date, $3, $4, $5, $6, $7, $8, $9, $10, $11)
       ON CONFLICT ON CONSTRAINT uq_vehicle_registrations_key DO NOTHING`,
      [
        a.vin,
        a.registeredOn,
        a.operCode,
        a.brand ?? null,
        a.model ?? null,
        a.makeYear ?? null,
        a.color ?? null,
        a.body ?? null,
        a.fuel ?? null,
        a.capacity ?? null,
        year,
      ],
    );
    await pool.query(
      `INSERT INTO vehicle_registry_imports (source_year, resource_id, resource_modified_at,
                                             imported_at, is_closed)
       VALUES ($1, $2, now() - interval '14 days', now() - interval '2 days', true)
       ON CONFLICT (source_year) DO NOTHING`,
      [year, `shots-${year}`],
    );
  }
}

async function login(page, email) {
  await page.goto("/login", { waitUntil: "load" });
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Пароль").fill(PASSWORD);
  await page.getByRole("button", { name: /Увійти/ }).click();
  // Щедрий таймаут: `next dev` збирає маршрут при першому зверненні.
  await page.waitForURL(/\/(filters|watches)/, { timeout: 180_000 });
}

/**
 * Перемкнути тему кнопкою в шапці — та сама послідовність, що в `theme-shots.mjs`.
 *
 * Кнопка циклічна, тому клікаємо доти, доки `data-theme-choice` не збігся.
 */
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

// 1. `no_vin` — 73 % реальних оголошень, головний кадр цієї серії.
const noVin = await seedListing(
  account.id,
  "Skoda Octavia 1.6 TDI, 2012",
  {
    car_brand: "Skoda",
    car_model: "Octavia",
    motor_year: 2012,
    fuel_type: "Дизель",
    color: "Сірий",
  },
  { price: 8500, currency: "USD" },
);

// 2. `not_found` — валідний VIN, порожній реєстр. Мітка знімка розшуку є, тож
//    вердикт тут `not_wanted`: саме так виглядає найчастіша «майже порожня»
//    відповідь.
await pool.query(
  `INSERT INTO registry_imports (dataset, imported_at, rows, skipped)
   VALUES ('stolen_vehicles', now(), 214000, 0)
   ON CONFLICT (dataset) DO UPDATE SET imported_at = EXCLUDED.imported_at`,
);
const notFound = await seedListing(
  account.id,
  "Volkswagen Passat B8, 2015",
  {
    vin_number: vinFor("NF"),
    car_brand: "Volkswagen",
    car_model: "Passat",
    motor_year: 2015,
    fuel_type: "Дизель",
  },
  { price: 14300, currency: "USD" },
);

// 3. `found` — ланцюжок із трьох дій, серед них дві технічні, і розбіжність
//    по року випуску (2017 у реєстрі проти 2019 в оголошенні).
const vinFound = vinFor("FD");
await seedRegistrations([
  {
    vin: vinFound,
    registeredOn: "2022-04-11",
    operCode: 315,
    brand: "TOYOTA",
    model: "CAMRY",
    makeYear: 2017,
    color: "ЧОРНИЙ",
    body: "СЕДАН",
    fuel: "БЕНЗИН",
    capacity: 2500,
  },
  {
    vin: vinFound,
    registeredOn: "2023-02-02",
    operCode: 254,
    brand: "TOYOTA",
    model: "CAMRY",
    makeYear: 2017,
  },
  {
    vin: vinFound,
    registeredOn: "2024-08-19",
    operCode: 440,
    brand: "TOYOTA",
    model: "CAMRY",
    makeYear: 2017,
  },
]);
const found = await seedListing(
  account.id,
  "Toyota Camry 2.5, 2019",
  {
    vin_number: vinFound,
    car_brand: "Toyota",
    car_model: "Camry",
    motor_year: 2019,
    color: "чорний",
    fuel_type: "Бензин",
    motor_engine_size_litre: "2.5",
  },
  { price: 21000, currency: "USD" },
);

// 4. `wanted` — найсильніший сигнал панелі.
const vinWanted = vinFor("WT");
await seedRegistrations([
  {
    vin: vinWanted,
    registeredOn: "2023-06-01",
    operCode: 315,
    brand: "BMW",
    model: "X5",
    makeYear: 2018,
    color: "ЧОРНИЙ",
    body: "УНІВЕРСАЛ",
    fuel: "ДИЗЕЛЬНЕ ПАЛИВО",
    capacity: 2993,
  },
]);
await pool.query(
  `INSERT INTO stolen_vehicles (vin, seized_on, brand, model, color, organ_unit)
   VALUES ($1, '2025-03-14'::date, 'BMW', 'X5', 'ЧОРНИЙ', 'ГУНП у м. Києві')`,
  [vinWanted],
);
const wanted = await seedListing(
  account.id,
  "BMW X5 xDrive30d, 2018",
  {
    vin_number: vinWanted,
    car_brand: "BMW",
    car_model: "X5",
    motor_year: 2018,
    color: "чорний",
    fuel_type: "Дизель",
    motor_engine_size_litre: "3.0",
  },
  { price: 38000, currency: "USD" },
);

// 5. Додатково: вибракування (код 540) — дешево, а сигнал сильний.
const vinScrapped = vinFor("SC");
await seedRegistrations([
  {
    vin: vinScrapped,
    registeredOn: "2021-09-03",
    operCode: 315,
    brand: "DAEWOO",
    model: "LANOS",
    makeYear: 2007,
    color: "ЗЕЛЕНИЙ",
    body: "СЕДАН",
    fuel: "БЕНЗИН",
    capacity: 1498,
  },
  {
    vin: vinScrapped,
    registeredOn: "2024-01-22",
    operCode: 540,
    brand: "DAEWOO",
    model: "LANOS",
    makeYear: 2007,
  },
]);
const scrapped = await seedListing(
  account.id,
  "Daewoo Lanos 1.5, 2007",
  {
    vin_number: vinScrapped,
    car_brand: "Daewoo",
    car_model: "Lanos",
    motor_year: 2007,
    color: "зелений",
    fuel_type: "Бензин",
    motor_engine_size_litre: "1.5",
  },
  { price: 2100, currency: "USD" },
);

// 6. `unknown` — знімка розшуку немає. Знімається **останнім**, бо знімає
//    мітку на всю базу: після нього кадри «не в розшуку» вийшли б інакшими.
//
//    ⚠️ Реєстрацію тут сіємо навмисно (задача #974). Без записів у реєстрі
//    статус — `not_found`, панель згортається в один рядок, і скороченого
//    рядка про неперевірений розшук на кадрі не було б узагалі: зняли б
//    повторення кадру «not-found» під чужою назвою.
const vinUnknown = vinFor("UK");
await seedRegistrations([
  {
    vin: vinUnknown,
    registeredOn: "2022-07-19",
    operCode: 315,
    brand: "RENAULT",
    model: "MEGANE",
    makeYear: 2016,
  },
]);
const unknownListing = await seedListing(
  account.id,
  "Renault Megane 1.5 dCi, 2016",
  {
    vin_number: vinUnknown,
    car_brand: "Renault",
    car_model: "Megane",
    motor_year: 2016,
    fuel_type: "Дизель",
  },
  { price: 9900, currency: "USD" },
);

const SHOTS = [
  { name: "no-vin", listingId: noVin },
  { name: "not-found", listingId: notFound },
  { name: "found", listingId: found },
  { name: "wanted", listingId: wanted },
  { name: "scrapped", listingId: scrapped },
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
      const panel = page.locator("[data-testid='vehicle-report']");
      await panel.waitFor({ state: "visible", timeout: 60_000 });
      await page.waitForTimeout(400);
      // Кадр самої панелі, а не всієї сторінки: предмет розмови — вона.
      await panel.screenshot({ path: `${outDir}vehicle-report-${name}-${theme}.png` });
      console.log(`знято: vehicle-report-${name}-${theme}`);

      /*
        ⚠️ Другий кадр — після кліку по `<summary>` (задача #1055). Клікаємо, а
        не ставимо `details.open` з JS: другий спосіб зняв би стан, до якого в
        браузері немає дороги. Згорнуті стани (`no-vin`, `not-found`) `<details>`
        не мають узагалі — для них `count()` дасть 0, і пари не буде.
      */
      const details = panel.locator("[data-testid='vehicle-report-details']");
      if ((await details.count()) > 0) {
        await details.locator("summary").click();
        await page.waitForTimeout(400);
        await panel.screenshot({ path: `${outDir}vehicle-report-${name}-expanded-${theme}.png` });
        console.log(`знято: vehicle-report-${name}-expanded-${theme}`);
      }
    }

    // `unknown` — після решти, бо знімає мітку знімка розшуку на всю базу.
    await pool.query("DELETE FROM registry_imports WHERE dataset = 'stolen_vehicles'");
    await page.goto(`/history/${unknownListing}`, { waitUntil: "networkidle" });
    const panel = page.locator("[data-testid='vehicle-report']");
    await panel.waitFor({ state: "visible", timeout: 60_000 });
    await page.waitForTimeout(400);
    await panel.screenshot({ path: `${outDir}vehicle-report-unknown-${theme}.png` });
    console.log(`знято: vehicle-report-unknown-${theme}`);
    // ⚠️ `unknown` не пришпилений — рядок про нього під згортанням, тож без
    // другого кадру цей стан на картинках не побачити взагалі.
    await panel.locator("[data-testid='vehicle-report-details'] summary").click();
    await page.waitForTimeout(400);
    await panel.screenshot({ path: `${outDir}vehicle-report-unknown-expanded-${theme}.png` });
    console.log(`знято: vehicle-report-unknown-expanded-${theme}`);
    // Повертаємо мітку — інакше друга тема зняла б інші кадри, ніж перша.
    await pool.query(
      `INSERT INTO registry_imports (dataset, imported_at, rows, skipped)
       VALUES ('stolen_vehicles', now(), 214000, 0)
       ON CONFLICT (dataset) DO UPDATE SET imported_at = EXCLUDED.imported_at`,
    );

    await context.close();
  }
} finally {
  await browser.close();
  await pool.end();
}

console.log(`готово: ${outDir}`);
