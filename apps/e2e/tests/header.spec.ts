import { expect, test } from "../src/fixtures";

/**
 * Розкладка шапки на межах, де вона й ламалася.
 *
 * Цей файл існує через цілком конкретну поломку. Рядок шапки — 736px
 * (`max-w-3xl` мінус `px-4`), і п'ятий розділ навігації («Стеження») переповнив
 * його: з підписами розділів контенту стало 815px. Стискатися в тому рядку вміє
 * лише пошта — і flex вичавив її рівно до нуля. Формально елемент був у DOM,
 * фактично користувач не бачив своєї адреси, а Playwright бачив `hidden`.
 *
 * Тому перевіряється не «пошта десь є», а **ненульова ширина** там, де вона
 * має бути, і чесна відсутність там, де на неї немає місця. Ширина — єдине,
 * що ловить цю поломку: `toBeVisible()` на 29px проходить так само, як на 160.
 */

test.describe("Розкладка шапки", () => {
  test("пошта в шапці або читається, або її чесно немає", async ({ signedIn: page, account }) => {
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    const email = page.getByText(account.email, { exact: true });

    // `md` (768–1023px): навігація самими іконками, пошта поміщається й читається.
    await page.setViewportSize({ width: 768, height: 800 });
    await expect(email).toBeVisible();
    const box = await email.boundingBox();
    // 100px — це «видно суттєвий шматок адреси», а не «елемент технічно є».
    // До полагодження тут було 29px, і саме тому впало не воно, а сусід.
    expect(box?.width ?? 0).toBeGreaterThan(100);

    // `lg`+ (від 1024px): підписи розділів забирають рядок, пошта схована —
    // не стиснута в нуль, а саме прибрана (`lg:hidden`).
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(email).toBeHidden();
  });

  test("рядок шапки не переповнюється на жодній із меж", async ({ signedIn: page }) => {
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    for (const width of [768, 1024, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      // Шапка лишається в один рядок: висота `h-14` (56px). Якщо контент не
      // вміщається, flex ламає логотип на два рядки й шапка росте — саме від
      // цього стоїть `whitespace-nowrap` у `site-header.tsx`.
      const height = await page
        .locator("header")
        .evaluate((el) => Math.round(el.getBoundingClientRect().height));
      expect(height, `шапка на ${width}px`).toBeLessThanOrEqual(57);
    }
  });
});
