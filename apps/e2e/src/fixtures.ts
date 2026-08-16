import { expect, test as base, type Page } from "@playwright/test";

import { createAccount, type Account } from "./backend";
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
