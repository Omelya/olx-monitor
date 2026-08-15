import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright для e2e-тестів застосунку.
 *
 * Запускається **тільки в контейнері** (`make test-e2e`), і це не примха:
 * задачі хвилі 1 не мали браузера на хості, і тест, який може запустити лише
 * людина зі своєю машиною, не запускається ніколи. Тому базова адреса за
 * замовчуванням — ім'я сервісу в docker-мережі, а не `localhost`.
 *
 * Один браузер (Chromium) і одна тема: мета цих тестів — перевірити, що
 * ланцюг «браузер → Next → API → Postgres» цілий, а не полювати на різницю
 * рушіїв. Кросбраузерність тут коштувала б утричі довшого прогону й нічого не
 * ловила б: власного CSS у застосунку майже немає, все з Tailwind і Base UI.
 */

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";

export default defineConfig({
  testDir: "./tests",
  outputDir: "./test-results",
  // Дочекатися Next і прогріти маршрути — див. src/global-setup.ts.
  globalSetup: "./src/global-setup.ts",

  // Тести самодостатні (кожен створює свого користувача й свої дані), тож
  // паралелити їх можна вільно — упирається все в пам'ять, а не в них.
  //
  // Один воркер за замовчуванням саме тому. Кожен воркер — це окремий
  // Chromium (пів гігабайта), а поруч у тій самій docker-машині живуть Next у
  // dev-режимі, Postgres і Redis. Заміряно на 8 ГБ: на трьох воркерах OOM-killer
  // забирає найбільший процес — dev-сервер Next, — і решта прогону падає з
  // `ERR_CONNECTION_REFUSED`, що на причину не натякає взагалі.
  // Є пам'ять — є паралельність: `E2E_WORKERS=4 make test-e2e`.
  fullyParallel: true,
  workers: Number(process.env.E2E_WORKERS) || 1,

  // Жодних `test.only` у комітах.
  forbidOnly: Boolean(process.env.CI),
  // Один повтор: перший запит до маршруту в dev-режимі Next компілює сторінку,
  // і на холодному старті це буває довше за будь-який розумний таймаут.
  // Справжню нестабільність це не ховає — вона видна в звіті як «flaky».
  retries: 1,

  reporter: [
    ["list"],
    // `open: never` обов'язково: усередині контейнера відкривати браузер нікому.
    ["html", { outputFolder: "./playwright-report", open: "never" }],
  ],

  // Таймаути щедрі не «про всяк випадок»: `next dev` збирає маршрут при
  // першому зверненні, і навіть після прогріву перше звернення воркера до
  // ще не відвіданого Route Handler-а буває довгим.
  timeout: 90_000,
  expect: { timeout: 20_000 },

  use: {
    baseURL,
    // Слід і скріншот лишаються тільки від того, що впало: інакше кожен
    // прогін залишав би сотні мегабайтів.
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
    actionTimeout: 30_000,
    navigationTimeout: 60_000,
    locale: "uk-UA",
    timezoneId: "Europe/Kyiv",
  },

  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
