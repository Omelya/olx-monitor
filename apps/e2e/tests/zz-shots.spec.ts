import { test } from "@playwright/test";

import { createAccount, createFilter, PASSWORD } from "../src/backend";

const CASES = [
  { name: "01-desktop-filters", width: 1280, url: "/filters" },
  { name: "02-desktop-history", width: 1280, url: "/history" },
  { name: "03-desktop-channels", width: 1280, url: "/channels" },
  { name: "04-desktop-filter-new", width: 1280, url: "/filters/new" },
  { name: "05-phone-360-filters", width: 360, url: "/filters" },
  { name: "06-phone-390-history", width: 390, url: "/history" },
];

test("скріншоти шапки з пунктом «Фільтри»", async ({ browser, baseURL }) => {
  const account = await createAccount();
  await createFilter(account, "iPhone 15 у Києві", { query: "iphone 15 pro" });
  for (const c of CASES) {
    const ctx = await browser.newContext({ viewport: { width: c.width, height: 800 }, baseURL });
    const page = await ctx.newPage();
    const r = await page.request.post("/api/auth/login", {
      data: { email: account.email, password: PASSWORD },
    });
    if (!r.ok()) throw new Error(`login failed: ${await r.text()}`);
    await page.goto(c.url);
    await page.waitForLoadState("networkidle");
    await page.screenshot({ path: `/app/shots/${c.name}.png` });
    await ctx.close();
  }
});
