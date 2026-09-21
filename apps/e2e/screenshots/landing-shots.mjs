/**
 * Скріншоти лендінгу — для звіту, не для тестів.
 *
 * Ганяється разово в контейнері e2e (там уже є Chromium і доступ до `web` по
 * імені сервісу):
 *
 *   docker compose ... run --rm e2e node screenshots/landing-shots.mjs
 *
 * Тестом це навмисно не є: поведінку кореня перевіряє `tests/landing.spec.ts`,
 * а тут потрібні саме картинки, які людина подивиться очима. Знімається
 * телефон і десктоп в обох темах: лендінг живе під зовнішніми посиланнями,
 * тобто здебільшого відкривається з телефона й у чужій темі.
 */

import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";

const baseURL = process.env.E2E_BASE_URL ?? "http://web:3000";
const outDir = new URL("./out/", import.meta.url).pathname;

const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 900 };

const SHOTS = [
  { name: "01-landing-desktop-light", colorScheme: "light", viewport: DESKTOP },
  { name: "02-landing-desktop-dark", colorScheme: "dark", viewport: DESKTOP },
  { name: "03-landing-phone-light", colorScheme: "light", viewport: PHONE },
  { name: "04-landing-phone-dark", colorScheme: "dark", viewport: PHONE },
];

async function shoot(browser, { name, colorScheme, viewport }) {
  const context = await browser.newContext({ colorScheme, viewport, locale: "uk-UA" });
  const page = await context.newPage();
  await page.goto(`${baseURL}/`, { waitUntil: "load" });
  // Заголовок — доказ, що це лендінг, а не форма входу: до цієї задачі
  // воротар відкидав гостя з кореня на `/login`.
  await page.getByRole("heading", { level: 1 }).waitFor({ state: "visible" });
  // Шрифти Geist вантажаться з мережі; без цього перший кадр ловить підміну.
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${outDir}${name}.png`, fullPage: true });
  console.log(`${name}: ${viewport.width}x${viewport.height} ${colorScheme}`);
  await context.close();
}

await mkdir(outDir, { recursive: true });
const browser = await chromium.launch();
for (const shot of SHOTS) {
  await shoot(browser, shot);
}
await browser.close();
