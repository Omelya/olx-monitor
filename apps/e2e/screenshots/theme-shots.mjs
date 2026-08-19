/**
 * Скріншоти трьох станів теми — для звіту, не для тестів.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` по
 * імені сервісу):
 *
 *   docker compose ... run --rm e2e node screenshots/theme-shots.mjs
 *
 * Тестом це навмисно не є: перевірку поведінки робить `tests/theme.spec.ts`,
 * а тут потрібні саме картинки, які людина подивиться очима.
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const outDir = new URL("./out/", import.meta.url).pathname;

/** Довести перемикач до потрібного стану: цикл із трьох положень. */
async function chooseTheme(page, choice) {
  const button = page.getByRole("button", { name: /^Тема:/ });
  await button.waitFor({ state: "visible" });
  for (let attempt = 0; attempt < 3; attempt++) {
    if ((await button.getAttribute("data-theme-choice")) === choice) return;
    await button.click();
    // next-themes малює клас на <html> синхронно, але дамо кадр на перемальовування.
    await page.waitForTimeout(150);
  }
}

async function shoot(context, { name, colorScheme, choice, path: route = "/login" }) {
  const page = await context.newPage();
  await page.emulateMedia({ colorScheme });
  await page.goto(route, { waitUntil: "load" });
  if (choice) {
    await chooseTheme(page, choice);
  }
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${outDir}${name}.png`, fullPage: false });
  const state = await page.evaluate(() => ({
    dark: document.documentElement.classList.contains("dark"),
    colorScheme: getComputedStyle(document.documentElement).colorScheme.trim(),
  }));
  console.log(`${name}: dark=${state.dark} color-scheme=${state.colorScheme}`);
  await page.close();
}

const SHOTS = [
  // Без вибору користувача — застосунок іде за системою.
  { name: "01-system-dark", colorScheme: "dark" },
  { name: "02-system-light", colorScheme: "light" },
  // Явний вибір, що суперечить системі: саме він раніше був незворотним.
  { name: "03-choice-light-on-dark-os", colorScheme: "dark", choice: "light" },
  { name: "04-choice-dark-on-light-os", colorScheme: "light", choice: "dark" },
  // Офлайн-сторінка на темному телефоні — вона віддається з кешу SW.
  { name: "05-offline-system-dark", colorScheme: "dark", path: "/offline" },
  { name: "06-offline-system-light", colorScheme: "light", path: "/offline" },
];

await mkdir(outDir, { recursive: true });
const browser = await chromium.launch();
try {
  for (const shot of SHOTS) {
    // Свіжий контекст на кадр: порожній localStorage — це і є стан «ще не обрав».
    const context = await browser.newContext({ baseURL, viewport: { width: 420, height: 780 } });
    await shoot(context, shot);
    await context.close();
  }
} finally {
  await browser.close();
}
