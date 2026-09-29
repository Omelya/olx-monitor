/**
 * Скріншоти блока «Ця ціна проти типової» — усі стани точності ключа.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` та
 * `postgres` по іменах сервісів):
 *
 *   docker compose -f docker-compose.yml -f docker-compose.override.yml \
 *     -f docker-compose.e2e.yml run --rm e2e node screenshots/benchmark-shots.mjs
 *
 * Тестом це не є й бути не має: перевірки живуть у
 * `apps/web/test/price-benchmark.test.ts`, а тут потрібні саме картинки, які
 * людина подивиться очима. Чи не читається `category` як помилка й чи не
 * розпливається речення на два технічні ярлики — можна судити лише оком.
 *
 * 🔴 **Нічого з `src/` сюди імпортувати не можна** (та сама засада, що в
 * `vehicle-report-shots.mjs`): скрипт запускає голий `node`, без завантажувача
 * Playwright, і безрозширений `import "./db"` падає з `ERR_MODULE_NOT_FOUND`.
 * Тому реєстрація йде звичайним `fetch`, а засівання — власним клієнтом `pg`.
 *
 * ⚠️ Скрипт **пише в базу** (оголошення й рядки `price_aggregates`) і не
 * прибирає за собою: це разовий прогін у dev-стеку, а не тест.
 *
 * ## Що саме тут знімається і чому саме це
 *
 * `scope` і `precision` — два **незалежні** виміри відповіді: перший каже, де
 * порівнювали, другий — що саме. Тому в серії є і `country` з `exact`
 * (рідкісна модель набрала 30 лише по країні — штатна й **хороша** відповідь),
 * і `city` з `category` (меблі й одяг, категорії без конфіга підсегментів —
 * тобто більшість OLX).
 *
 * Стану `precision: null` окремого кадру тут немає навмисно: текст для нього
 * **байт у байт** такий самий, як для `category` (поля немає в `required`
 * схеми, і відсутній вимір просто не згадується), тож кадр був би копією
 * третього. Рівність цих двох текстів тримає юніт-тест
 * «precision === null — поведінка рівно така, як до задачі». Останній кадр —
 * `unknown`, де чисел немає взагалі.
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { randomUUID } from "node:crypto";

import pg from "pg";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const apiURL = process.env.E2E_API_URL ?? "http://api:8000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PASSWORD = "e2e-correct-horse-battery";

/**
 * Марка з гілки «Легкові автомобілі» (108) — саме такий id лежить у живих
 * авто-оголошеннях, і саме на ньому спрацьовує конфіг підсегментів. Той самий
 * id, що в `apps/api/tests/test_price_benchmark.py`.
 */
const KIA = 1037;
/** Категорія поза будь-яким конфігом підсегментів: «Нерухомість». */
const UNCONFIGURED_CATEGORY = 1;
const REGION = 25;
const CITY = 268;
/** `MIN_SEGMENT_LISTINGS` з `app/services/price_benchmark.py` — рівно поріг. */
const MIN_SEGMENT_LISTINGS = 30;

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

/**
 * Номер цінового кошика — дослівний порт `bucket_index()` з
 * `app/services/price_aggregates.py`.
 *
 * Дублювання тут свідоме: скрипт кладе рядки в `price_aggregates` в обхід
 * агрегатора, а шкала зафіксована константами й **не залежить від даних**, тож
 * розійтися цим двом формулам нічим. Хардкодити самі номери було б гірше —
 * з числа `23` не видно, якій ціні воно відповідає.
 */
const BUCKET_MIN = 100;
const BUCKETS_PER_DECADE = 8;
const BUCKET_MAX_INDEX = 47;
function bucketIndex(price) {
  if (price < BUCKET_MIN) return 0;
  return Math.min(
    1 + Math.floor(Math.log10(price / BUCKET_MIN) * BUCKETS_PER_DECADE),
    BUCKET_MAX_INDEX,
  );
}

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
 * `raw->'params'` авто-оголошення: підсегмент рахується в SQL саме з нього, а
 * не з колонок. Порожня модель означає «моделі в оголошенні немає», і тоді
 * ключ узагалі не складеться — рівно як у частини живих оголошень.
 */
function carParams({ model, year }) {
  const params = [];
  if (model) {
    params.push({
      key: "model",
      name: "Модель",
      type: "select",
      value: { key: model, label: model.toUpperCase() },
    });
  }
  if (year) {
    params.push({
      key: "motor_year",
      name: "Рік випуску",
      type: "input",
      value: { key: String(year), label: String(year) },
    });
  }
  return params;
}

/** Оголошення, видиме цьому користувачеві (видимість дає стеження). */
async function seedListing(
  userId,
  title,
  { price, currency = "UAH", categoryId = KIA, regionId = REGION, cityId = CITY, params = [] },
) {
  const olxId = nextOlxId();
  const listing = await pool.query(
    `INSERT INTO listings (olx_id, url, title, price, currency, category_id, category_type,
                           region_id, city_id, raw)
     VALUES ($1, $2, $3, $4, $5, $6, 'offer', $7, $8, $9::jsonb) RETURNING id`,
    [
      olxId,
      `https://www.olx.ua/d/uk/obyavlenie/shots-${olxId}.html`,
      title,
      price,
      currency,
      categoryId,
      regionId,
      cityId,
      JSON.stringify({ params }),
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

/**
 * Один кошик розподілу. `subsegment: null` — уся категорія, тобто рівно те, що
 * дає `precision: "category"`; `regionId`/`cityId` рівні `null` — зріз по
 * країні. Унікальний ключ `NULLS NOT DISTINCT`, тож `ON CONFLICT` спрацьовує
 * і на NULL-ах.
 */
async function putBucket({
  price,
  listings,
  currency = "UAH",
  categoryId = KIA,
  regionId = REGION,
  cityId = CITY,
  subsegment = null,
}) {
  await pool.query(
    `INSERT INTO price_aggregates (category_id, region_id, city_id, subsegment, currency,
                                   day, bucket, listings)
     VALUES ($1, $2, $3, $4, $5, (now() AT TIME ZONE 'utc')::date, $6, $7)
     ON CONFLICT (category_id, region_id, city_id, subsegment, currency, day, bucket)
       DO UPDATE SET listings = price_aggregates.listings + EXCLUDED.listings`,
    [categoryId, regionId, cityId, subsegment, currency, bucketIndex(price), listings],
  );
}

/**
 * Вхід через Route Handler, а не через форму — те саме, що робить `signIn()` у
 * `src/fixtures.ts:101`: `POST /api/auth/login` кладе в контекст браузера ті
 * самі httpOnly-куки, що й форма.
 *
 * ⚠️ **Форму тут пробували, і вона течею не варта.** Заповнити поля й чекати
 * `waitForURL` означає ганятися за редиректом Server Action-а — відома в цьому
 * проєкті гонка, через яку скрипт падав по таймауту вже **після** успішного
 * `POST /auth/login` (200 в логах API). Вхід тут — не предмет знімка, тож
 * перевіряти його двадцять разів нема сенсу.
 */
async function login(page, email) {
  const response = await page.request.post("/api/auth/login", {
    data: { email, password: PASSWORD },
  });
  const body = await response.text();
  if (!response.ok() || body.includes('"ok":false')) {
    throw new Error(`вхід ${email} не вдався: ${response.status()} ${body}`);
  }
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

// 1. `exact` + `city` — найточніша відповідь, яку вміє агрегат: саме ця модель
//    і цей кошик року, та ще й у своєму місті. Головний кадр серії.
await putBucket({
  price: 27000,
  listings: MIN_SEGMENT_LISTINGS,
  subsegment: "model=ceed;year=2014-2015",
});
const exact = await seedListing(account.id, "Kia Ceed 1.6, 2015", {
  price: 18000,
  params: carParams({ model: "ceed", year: 2015 }),
});

// 2. `model` + `city` — «модель+рік» не набрала, модель без року набрала. Щоб
//    сходинка `exact` справді не спрацювала, її ключ лишаємо тонким (<30) на
//    **усіх трьох** рівнях гео, а не лише в місті.
await putBucket({ price: 31000, listings: 4, subsegment: "model=sportage;year=2018-2019" });
await putBucket({
  price: 31000,
  listings: MIN_SEGMENT_LISTINGS + 58,
  subsegment: "model=sportage",
});
const model = await seedListing(account.id, "Kia Sportage 2.0, 2019", {
  price: 29500,
  params: carParams({ model: "sportage", year: 2019 }),
});

// 3. `category` + `city` — категорія без конфіга підсегментів. Це **більшість
//    OLX** (меблі, одяг, нерухомість), а не крайовий випадок, і кадр потрібен
//    саме щоб побачити: текст для них не виглядає ні зламаним, ні вибачливим.
await putBucket({
  price: 24000,
  listings: MIN_SEGMENT_LISTINGS + 1174,
  categoryId: UNCONFIGURED_CATEGORY,
});
const category = await seedListing(account.id, "Диван кутовий, розкладний", {
  price: 41000,
  categoryId: UNCONFIGURED_CATEGORY,
});

// 4. `exact` + `country` — 🔴 доказ незалежності вимірів. Рідкісна модель, яка
//    набрала поріг лише по всій країні: точний ключ по країні точніший за
//    розмитий у місті, тому сервіс і звужує спершу ключем, а вже потім гео.
await putBucket({
  price: 420000,
  listings: MIN_SEGMENT_LISTINGS,
  subsegment: "model=stinger;year=2018-2019",
  regionId: null,
  cityId: null,
});
const rare = await seedListing(account.id, "Kia Stinger GT 3.3, 2019", {
  price: 310000,
  params: carParams({ model: "stinger", year: 2019 }),
});

// 5. `unknown` — названа відповідь: ні чисел, ні уточнень, ні нуля. Агрегатів
//    для цього оголошення не сіємо взагалі.
const unknown = await seedListing(account.id, "Kia Rio 1.4, 2013", {
  price: 7600,
  params: carParams({ model: "rio", year: 2013 }),
});

const SHOTS = [
  { name: "exact-city", listingId: exact },
  { name: "model-city", listingId: model },
  { name: "category-city", listingId: category },
  { name: "exact-country", listingId: rare },
  { name: "unknown", listingId: unknown },
];

const browser = await chromium.launch();

try {
  for (const theme of ["light", "dark"]) {
    // Свіжий контекст на тему: вибір теми осідає в localStorage, і лишати
    // його між серіями означало б залежати від порядку кадрів.
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 1000 } });
    const page = await context.newPage();
    await login(page, account.email);
    // Тему перемикає кнопка в шапці, тож спершу потрібна будь-яка сторінка
    // кабінету. Щедрий таймаут: `next dev` збирає маршрут при першому
    // зверненні.
    await page.goto("/filters", { waitUntil: "networkidle", timeout: 180_000 });
    await chooseTheme(page, theme);

    for (const { name, listingId } of SHOTS) {
      await page.goto(`/history/${listingId}`, { waitUntil: "networkidle" });
      const block = page.locator("[data-testid='price-benchmark']");
      await block.waitFor({ state: "visible", timeout: 60_000 });
      await page.waitForTimeout(400);
      // Кадр самого блока, а не всієї сторінки: предмет розмови — він.
      await block.screenshot({ path: `${outDir}price-benchmark-${name}-${theme}.png` });
      console.log(`знято: price-benchmark-${name}-${theme}`);
    }

    await context.close();
  }
} finally {
  await browser.close();
  await pool.end();
}

console.log(`готово: ${outDir}`);
