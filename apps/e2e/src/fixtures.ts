import { expect, test as base, type Page } from "@playwright/test";

import {
  createAccount,
  createAdminAccount,
  freshTotp,
  type Account,
  type AdminAccount,
} from "./backend";
import { closeDb } from "./db";

/**
 * Спільна обв'язка тестів.
 *
 * **Кожен тест — свій користувач.** Це головна умова незалежності: тести йдуть
 * паралельно в одній базі, і будь-яка спільна фікстура «тестовий користувач»
 * означала б, що один тест бачить фільтри іншого. Створення йде через API —
 * форму реєстрації перевіряє окремий тест, а решті вона не потрібна.
 *
 * **Сесія ставиться запитом, а не формою.** `page.request` ділить куки з
 * контекстом браузера, тож `POST /api/auth/login` кладе ті самі httpOnly-куки,
 * які поставила б форма. Двадцять тестів, які починаються з клікання по
 * `/login`, перевіряли б вхід двадцять разів і нічого не додавали.
 */

interface Fixtures {
  /** Щойно створений користувач із власною парою токенів. */
  account: Account;
  /** Сторінка з уже встановленою сесією `account`. */
  signedIn: Page;
  /**
   * Суперадміністратор із увімкненою 2FA — свій на кожен тест.
   *
   * Тут є рівно те, без чого адмінка не відкривається взагалі: роль і другий
   * фактор.
   */
  adminAccount: AdminAccount;
  /** Сторінка з уже пройденими **обома** кроками входу адміністратора. */
  signedInAdmin: Page;
  /**
   * **Модератор** із увімкненою 2FA — окремо від суперадміністратора.
   *
   * 🔴 Потрібен рівно для тверджень про те, чого модератор **не** бачить:
   * кнопок полиці, ролі й перегляду вмісту. Роль тут не деталь налаштування, а
   * предмет тесту, і підмінити її прапорцем у наявній фікстурі не можна —
   * розкладка прав приїжджає з `readMe()`, тобто з бекенда, і перевіряти
   * треба саме її.
   */
  moderatorAccount: AdminAccount;
  /** Сторінка з уже пройденими обома кроками входу модератора. */
  signedInModerator: Page;
}

interface WorkerFixtures {
  /** Закриває пул з'єднань до Postgres у кінці роботи воркера. */
  database: void;
}

export const test = base.extend<Fixtures, WorkerFixtures>({
  account: async ({}, use) => {
    await use(await createAccount());
  },

  signedIn: async ({ page, account }, use) => {
    await signIn(page, account.email, account.password);
    await use(page);
  },

  adminAccount: async ({}, use) => {
    await use(await createAdminAccount());
  },

  signedInAdmin: async ({ page, adminAccount }, use) => {
    await signInAsAdmin(page, adminAccount);
    await use(page);
  },

  moderatorAccount: async ({}, use) => {
    await use(await createAdminAccount("moderator", "e2e-moder"));
  },

  signedInModerator: async ({ page, moderatorAccount }, use) => {
    // Вхід той самий двокроковий: 2FA вимагається від будь-якої адмінської
    // ролі, а не лише від суперадміна.
    await signInAsAdmin(page, moderatorAccount);
    await use(page);
  },

  database: [
    async ({}, use) => {
      await use();
      await closeDb();
    },
    { scope: "worker", auto: true },
  ],
});

export { expect } from "@playwright/test";

/** Покласти в контекст браузера ті самі куки, що й форма входу. */
export async function signIn(page: Page, email: string, password: string): Promise<void> {
  const response = await page.request.post("/api/auth/login", { data: { email, password } });
  expect(response.ok(), `вхід ${email} не вдався: ${await response.text()}`).toBe(true);
}

/**
 * Вхід адміністратора — **два кроки**, бо в нього увімкнена 2FA.
 *
 * 🔴 **Челендж приїжджає з HTTP 200, а не з помилкою.** Route Handler входу
 * віддає `{ ok: false, code: "mfa_required" }` зі статусом 200, тож
 * `response.ok()` тут правда, і перевірка самого статусу цей стан не побачила
 * б — сесія лишилася б непоставленою, а тест упав би десь далі на «сторінка не
 * та». Розпізнаємо за `code`.
 *
 * ⚠️ **Код береться `nextTotp`, а не `totp`.** Той, яким щойно підтверджували
 * підключення, **витрачений**: бекенд не приймає один код двічі (захист від
 * повтору), і `totp()` у ті самі 30 секунд віддав би саме його.
 */
export async function signInAsAdmin(page: Page, admin: AdminAccount): Promise<void> {
  const first = await page.request.post("/api/auth/login", {
    data: { email: admin.email, password: admin.password },
  });
  expect(first.ok(), `перший крок входу ${admin.email}: ${await first.text()}`).toBe(true);

  const body = (await first.json()) as { ok?: boolean; code?: string };
  if (body.code !== "mfa_required") {
    // 2FA має бути увімкнена — інакше адмінські маршрути віддадуть
    // `admin_mfa_required`, і тест побачить екран-гейт замість розділу.
    throw new Error(`${admin.email}: очікували челендж 2FA, отримали ${JSON.stringify(body)}`);
  }

  const second = await page.request.post("/api/auth/login/mfa", {
    data: { code: freshTotp(admin.totpSecret, admin.usedCode) },
  });
  const secondBody = (await second.json()) as { ok?: boolean };
  // Статусу тут теж не досить: `{ ok: false }` цілком приїжджає з 200.
  expect(
    second.ok() && secondBody.ok === true,
    `другий крок входу ${admin.email}: ${second.status()} ${JSON.stringify(secondBody)}`,
  ).toBe(true);
}
