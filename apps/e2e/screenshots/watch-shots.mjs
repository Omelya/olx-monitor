/**
 * Скріншоти розділу «Стеження» — для звіту, не для тестів.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` по
 * імені сервісу):
 *
 *   docker compose ... run --rm e2e node screenshots/watch-shots.mjs
 *
 * Тестом це навмисно не є: e2e для стежень — наступна задача, а тут потрібні
 * саме картинки, які людина подивиться очима.
 *
 * ⚠️ Дані сюди **не створюються**: стеження в трьох станах засіяні прямо в
 * Postgres (див. звіт), бо `gone` і `deleted` через API не отримати — їх
 * ставить воркер за годинником. Скрипт лише логіниться й фотографує.
 *
 * Помилку посилання беремо ту, що працює **офлайн**: `parse_offer_id()`
 * відхиляє сторінку пошуку ще до будь-якого походу в мережу, тож кадр
 * знімається без живого OLX.
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const outDir = new URL("./out/", import.meta.url).pathname;

const EMAIL = process.env.SHOT_EMAIL ?? "watcher@example.com";
const PASSWORD = process.env.SHOT_PASSWORD ?? "Watcher12345!";

async function login(page, email = EMAIL, password = PASSWORD) {
  await page.goto("/login", { waitUntil: "load" });
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Пароль").fill(password);
  await page.getByRole("button", { name: /Увійти/ }).click();
  // Щедрий таймаут не «про всяк випадок»: `next dev` збирає маршрут при
  // першому зверненні, і холодний старт буває довшим за хвилину.
  await page.waitForURL(/\/(filters|watches)/, { timeout: 180_000 });
}

async function shot(page, name) {
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${outDir}${name}.png`, fullPage: true });
  console.log(`знято: ${name}`);
}

await mkdir(outDir, { recursive: true });
const browser = await chromium.launch();
const context = await browser.newContext({
  baseURL,
  viewport: { width: 1280, height: 900 },
});

try {
  // 0. Порожній стан — окремим користувачем, у якого стежень ще немає.
  if (process.env.SHOT_EMPTY_EMAIL) {
    const empty = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const emptyPage = await empty.newPage();
    await login(
      emptyPage,
      process.env.SHOT_EMPTY_EMAIL,
      process.env.SHOT_EMPTY_PASSWORD ?? PASSWORD,
    );
    await emptyPage.goto("/watches", { waitUntil: "load" });
    await emptyPage.waitForTimeout(1200);
    await emptyPage.screenshot({ path: `${outDir}561-01-empty-state.png`, fullPage: true });
    console.log("знято: 561-01-empty-state");
    await empty.close();
  }

  const page = await context.newPage();
  await login(page);

  // 1. Список у трьох станах: active + gone + deleted.
  await page.goto("/watches", { waitUntil: "load" });
  await page.waitForSelector("[data-status]", { timeout: 60_000 });
  await shot(page, "561-02-list-three-states");

  // 2. Форма додавання — крупним планом, зі знятими прапорцями теж.
  await page.goto("/watches", { waitUntil: "load" });
  await shot(page, "561-03-add-form");

  // 3. Помилка посилання: сторінка пошуку замість оголошення. Офлайн.
  await page.getByLabel("Посилання на оголошення").fill("https://www.olx.ua/list/q-iphone-15/");
  await page.getByRole("button", { name: /Стежити за оголошенням/ }).click();
  await page.waitForTimeout(2500);
  await shot(page, "561-04-link-error-search-page");

  // 4. Підказка «оберіть хоча б одну подію» — до відправки, а не після.
  await page.goto("/watches", { waitUntil: "load" });
  // Клікаємо по видимому підпису, а не по `getByLabel`: Base UI Checkbox
  // тримає під собою прихований `<input aria-hidden>`, і Playwright його не
  // дотискає («element is outside of the viewport»).
  for (const label of [
    "Ціна змінилася",
    "Змінився опис або заголовок",
    "Оголошення зняли або воно повернулося",
  ]) {
    await page.getByText(label, { exact: true }).click();
  }
  await shot(page, "561-05-no-notifications-hint");

  // 5. Форма редагування, розкрита в картці активного стеження.
  await page.goto("/watches", { waitUntil: "load" });
  await page
    .getByRole("button", { name: /^Редагувати стеження/ })
    .first()
    .click();
  await shot(page, "561-06-edit-in-card");

  // 6. Діалог видалення.
  await page.goto("/watches", { waitUntil: "load" });
  await page
    .getByRole("button", { name: /^Видалити стеження/ })
    .first()
    .click();
  await shot(page, "561-07-delete-dialog");

  // 7. Мобільна ширина — картки й форма на телефоні.
  const mobile = await browser.newContext({
    baseURL,
    viewport: { width: 390, height: 844 },
    storageState: await context.storageState(),
  });
  const mobilePage = await mobile.newPage();
  await mobilePage.goto("/watches", { waitUntil: "load" });
  await mobilePage.waitForSelector("[data-status]", { timeout: 60_000 });
  await mobilePage.waitForTimeout(600);
  await mobilePage.screenshot({ path: `${outDir}561-08-mobile.png`, fullPage: true });
  console.log("знято: 561-08-mobile");

  // 8. Темна тема — картки в трьох станах мають читатися й там.
  const dark = await browser.newContext({
    baseURL,
    viewport: { width: 1280, height: 900 },
    colorScheme: "dark",
    storageState: await context.storageState(),
  });
  const darkPage = await dark.newPage();
  await darkPage.goto("/watches", { waitUntil: "load" });
  await darkPage.waitForSelector("[data-status]", { timeout: 60_000 });
  await darkPage.waitForTimeout(600);
  await darkPage.screenshot({ path: `${outDir}561-09-dark.png`, fullPage: true });
  console.log("знято: 561-09-dark");

  // 9. Ширина, на якій підписи в шапці зникають (md): перевірка, що п'ятий
  //    розділ не зламав шапку — саме заради цього мірялася межа `lg`.
  const nav = await browser.newContext({
    baseURL,
    viewport: { width: 768, height: 700 },
    storageState: await context.storageState(),
  });
  const navPage = await nav.newPage();
  await navPage.goto("/watches", { waitUntil: "load" });
  await navPage.waitForTimeout(600);
  await navPage.screenshot({ path: `${outDir}561-10-header-768.png`, fullPage: false });
  console.log("знято: 561-10-header-768");
} finally {
  await browser.close();
}
