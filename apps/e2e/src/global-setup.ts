import { chromium, request, type BrowserContext, type FullConfig } from "@playwright/test";

import { createAccount, createFilter, type Account, PASSWORD, uniqueEmail } from "./backend";
import { seedFilterListing, seedNotificationRow, verificationToken, closeDb } from "./db";

/**
 * Дочекатися застосунку й прогріти маршрути перед прогоном.
 *
 * Дві різні причини, і обидві про dev-режим Next.js.
 *
 * 1. **Готовність.** `docker compose run` віддає керування, щойно контейнер
 *    `web` стартував, а не коли Next дослухав порт. Без очікування перший тест
 *    падав би на `ECONNREFUSED` приблизно завжди.
 * 2. **Перша компіляція.** `next dev` збирає маршрут при першому зверненні —
 *    і серверну частину, і клієнтські чанки. Заміряно: холодний перехід у
 *    браузері на непрогрітий маршрут займає десятки секунд, а якщо в цей
 *    момент туди ж стукають інші воркери, вони чекають усі разом і не
 *    вкладаються в жоден розумний таймаут. Тому прогрів іде **справжнім
 *    браузером**: простий HTTP-запит компілює лише серверну половину, а чанки
 *    лишилися б на перший тест.
 *
 * Проти прод-збірки e2e не ганяються навмисно: у production-режимі Next
 * ставить куки сесії з прапорцем `Secure`, і браузер по звичайному `http://`
 * їх просто викидає — увійти в застосунок неможливо. Перевіряти прод-образ
 * треба за TLS, і це окрема задача.
 */

const ROUTES = [
  "/login",
  "/register",
  "/filters",
  "/filters/new",
  "/channels",
  "/history",
  // Ті самі захищені сторінки під сесією: без них перший тест, що йде на
  // /watches чи /settings, компілював би маршрут посеред прогону — і саме на
  // цьому «підвисали» account-email.spec.ts (/settings) і settings.spec.ts.
  "/watches",
  "/settings",
];

/**
 * Динамічні маршрути — окремо: `next dev` компілює кожен параметризований
 * маршрут при першому зверненні зі **справжнім** id, тож прогріти їх можна лише
 * посіявши під warmup-акаунт реальні дані. Без цього маршрут збирається посеред
 * прогону, у найгірший момент — коли поруч уже працює браузер, — і клік у нього
 * не вкладається в таймаут (це й ловили filter-listings та history).
 *
 * Прогрівається саме сторінка (`waitUntil: "load"`), а не серверна половина
 * HTTP-запитом: клієнтські чанки динамічного маршруту компілюються окремо, і
 * без справжнього рендера в браузері вони лишилися б на перший тест.
 */
async function warmupDynamicRoutes(context: BrowserContext, account: Account): Promise<void> {
  const filter = await createFilter(account, "Прогрів", { query: "warmup" });
  // Стрічка фільтра (`/filters/[id]/listings`) показує посіяні збіги, тож для
  // повного рендера кладемо один рядок.
  await seedFilterListing({ filterId: filter.id, title: "Прогрів стрічки", price: 1000 });
  // Історія оголошення (`/history/[id]`) відкривається за id оголошення, який
  // повертає `seedNotificationRow`.
  const seeded = await seedNotificationRow({
    userId: account.id,
    filterId: filter.id,
    title: "Прогрів історії",
    price: 1000,
    currency: "UAH",
  });

  const routes = [
    `/filters/${filter.id}`,
    `/filters/${filter.id}/listings`,
    `/history/${seeded.listingId}`,
  ];
  const page = await context.newPage();
  for (const route of routes) {
    await page.goto(route, { timeout: 180_000, waitUntil: "load" }).catch(() => undefined);
  }
  await page.close();
}

/**
 * `/email/verify` — гостьовий маршрут із токеном у query. Компілюється теж при
 * першому зверненні, а першим до нього доходив account-email.spec.ts і платив
 * компіляцію в тесті. Прогрів палить токен, тому йде на **окремому** акаунті,
 * якого жоден тест не чіпає, і в **гостьовому** контексті — сторінка розрахована
 * на невходженого користувача.
 */
async function warmupVerifyRoute(guest: BrowserContext): Promise<void> {
  const throwaway = await createAccount("warmup-verify");
  const token = await verificationToken(throwaway.email);
  const page = await guest.newPage();
  await page
    .goto(`/email/verify?token=${encodeURIComponent(token)}`, {
      timeout: 180_000,
      waitUntil: "load",
    })
    .catch(() => undefined);
  await page.close();
}

async function waitForApp(baseURL: string): Promise<void> {
  const deadline = Date.now() + 180_000;
  const probe = await request.newContext({ baseURL });
  try {
    for (;;) {
      try {
        const response = await probe.get("/login", { timeout: 20_000 });
        if (response.ok()) {
          return;
        }
      } catch {
        // Ще не піднявся — це очікувано, поки не вийшов час.
      }
      if (Date.now() > deadline) {
        throw new Error(`Застосунок не піднявся за 3 хвилини: ${baseURL}`);
      }
      await new Promise((resolve) => setTimeout(resolve, 2_000));
    }
  } finally {
    await probe.dispose();
  }
}

export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL ?? "http://web:3000";

  await waitForApp(baseURL);

  // Захищені маршрути компілюються лише тоді, коли до них справді доходить
  // рендер: гостя middleware розвертає на /login ще до сторінки. Тому прогрів
  // іде під справжньою сесією.
  const account = await createAccount("warmup");
  const browser = await chromium.launch();
  const context = await browser.newContext({ baseURL });
  try {
    // Route Handler-и компілюються окремо від сторінок, і кожен — при першому
    // зверненні. Непрогріта реєстрація коштувала б одному тесту двадцяти
    // секунд у стані «Створюємо акаунт…».
    const throwaway = uniqueEmail("warmup-bff");
    await context.request.post("/api/auth/register", {
      data: { email: throwaway, password: PASSWORD, passwordConfirm: PASSWORD },
      timeout: 120_000,
    });
    await context.request.post("/api/auth/logout", { timeout: 120_000 });
    await context.request.post("/api/auth/login", {
      data: { email: account.email, password: account.password },
      timeout: 120_000,
    });
    const page = await context.newPage();
    for (const route of ROUTES) {
      // Перший прохід по холодному маршруту буває довгим — це нормально й
      // саме заради цього тут і стоїть. Помилка прогріву тести не зупиняє:
      // хай краще впаде конкретний тест зі своїм зрозумілим слідом.
      await page.goto(route, { timeout: 180_000, waitUntil: "load" }).catch(() => undefined);
    }
    await page.close();
    await warmupDynamicRoutes(context, account).catch(() => undefined);

    // `/email/verify` — гостьовий, тож окремий контекст без сесії.
    const guest = await browser.newContext({ baseURL });
    try {
      await warmupVerifyRoute(guest).catch(() => undefined);
    } finally {
      await guest.close();
    }
  } finally {
    await context.close();
    await browser.close();
    // Прогрів сіяв дані напряму в Postgres — закриваємо пул, інакше процес
    // setup висів би на відкритому з'єднанні.
    await closeDb();
  }
}
