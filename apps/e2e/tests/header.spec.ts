import { expect, test } from "../src/fixtures";
import { openNavDrawer, sectionNav } from "../src/ui";

/**
 * Розкладка навігації на межах, де вона ламалася.
 *
 * Розділи більше не живуть у рядку шапки: на ПК вони стоять у постійному лівому
 * sidebar, на телефоні — у висувній панелі за гамбургером. Переїзд стався саме
 * через те, що цей файл колись і ловив: у рядок шапки навігація з підписами не
 * вміщалася, і flex вичавлював сусідів (насамперед пошту) до нульової ширини —
 * формально елемент був у DOM, фактично людина його не бачила.
 *
 * 🔴 **Тому тут і далі перевіряється ШИРИНА, а не `toBeVisible()`.** Це
 * головний урок старої поломки, і він переживає редизайн: `toBeVisible()` на
 * стиснутому до 29px підписі проходить так само, як на повному. Вимірювання
 * ширини — єдине, що відрізняє «видно» від «є в розмітці».
 *
 * Межа між панелями — `lg` (1024px): від неї показується sidebar, нижче —
 * гамбургер.
 */

/** Ширина, з якої підпис розділу вважається прочитаним, а не «технічно присутнім». */
const READABLE_LABEL_PX = 40;

const SECTIONS = ["Фільтри", "Стеження", "Історія", "Сповіщення", "Налаштування"];

test.describe("Розкладка навігації", () => {
  test("на ПК видно sidebar, і підписи розділів читаються", async ({ signedIn: page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    const nav = sectionNav(page);
    await expect(nav).toBeVisible();

    for (const name of SECTIONS) {
      const link = nav.getByRole("link", { name, exact: true });
      await expect(link, `розділ «${name}» у sidebar`).toBeVisible();
      // Та сама причина, що й у старому тесті про пошту: вузький, але
      // присутній елемент — це поломка, яку `toBeVisible()` не бачить.
      const box = await link.boundingBox();
      expect(box?.width ?? 0, `ширина підпису «${name}»`).toBeGreaterThan(READABLE_LABEL_PX);
    }

    // Гамбургер на ПК зайвий: sidebar і так перед очима.
    await expect(page.getByRole("button", { name: "Відкрити меню" })).toBeHidden();
  });

  test("на телефоні розділів у шапці немає, є гамбургер", async ({ signedIn: page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    // Ані вкладок у шапці, ані sidebar: на цій ширині єдиний шлях до розділів —
    // кнопка. Перевіряємо по всій сторінці, а не в межах `<header>`, щоб не
    // проґавити панель, яка лишилася видимою десь поруч.
    await expect(page.getByRole("link", { name: "Стеження", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Відкрити меню" })).toBeVisible();
  });

  test("гамбургер відкриває панель з усіма розділами", async ({ signedIn: page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    const nav = await openNavDrawer(page);

    for (const name of SECTIONS) {
      const link = nav.getByRole("link", { name, exact: true });
      await expect(link, `розділ «${name}» у панелі`).toBeVisible();
      const box = await link.boundingBox();
      expect(box?.width ?? 0, `ширина підпису «${name}»`).toBeGreaterThan(READABLE_LABEL_PX);
    }
  });

  test("Esc закриває панель", async ({ signedIn: page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto("/filters");
    const nav = await openNavDrawer(page);

    await page.keyboard.press("Escape");

    await expect(nav).toBeHidden();
  });

  test("клік по розділу закриває панель і веде куди треба", async ({ signedIn: page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto("/filters");
    const nav = await openNavDrawer(page);

    await nav.getByRole("link", { name: "Історія", exact: true }).click();

    await expect(page).toHaveURL(/\/history$/);
    // 🔴 Головне твердження тесту: без цього панель лишалася б розкритою над
    // новою сторінкою — людина натиснула «Історія», а бачить ту саму навігацію.
    await expect(nav).toBeHidden();
  });

  test("шапка не переповнюється на жодній із меж", async ({ signedIn: page }) => {
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    for (const width of [390, 768, 1024, 1280]) {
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

  test("пошта в шапці читається там, де для неї є місце", async ({ signedIn: page, account }) => {
    await page.goto("/filters");
    await expect(page.getByRole("heading", { name: "Мої фільтри" })).toBeVisible();

    const email = page.locator("header").getByText(account.email, { exact: true });

    // Від `md` і вище пошта показується **скрізь**: розділи поїхали з рядка,
    // і причина ховати її від `lg` (`lg:hidden`) зникла разом із ними.
    for (const width of [768, 1024, 1280]) {
      await page.setViewportSize({ width, height: 800 });
      await expect(email, `пошта на ${width}px`).toBeVisible();
      const box = await email.boundingBox();
      // 100px — це «видно суттєвий шматок адреси», а не «елемент технічно є».
      // Саме це число колись і зловило поломку, коли пошті лишалося 29px.
      expect(box?.width ?? 0, `ширина пошти на ${width}px`).toBeGreaterThan(100);
    }

    // До `md` її немає чесно: у рядку стоїть гамбургер, а повна адреса завжди
    // є на `/settings` у картці «Обліковий запис».
    await page.setViewportSize({ width: 390, height: 800 });
    await expect(email).toBeHidden();
  });
});
