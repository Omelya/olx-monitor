import { expect, type Locator, type Page, type Response } from "@playwright/test";

/**
 * Дії над складеними полями форми.
 *
 * Селектори тут — **за роллю й доступною назвою**, а не за класами Tailwind:
 * клас `bg-card rounded-xl border p-4` змінюється при першому ж редизайні й
 * нічого не каже про призначення елемента, тоді як «комбобокс із підписом
 * Область» лишається собою, поки існує сама форма. Побічний ефект приємний:
 * тест, який не може знайти елемент за роллю, зазвичай знайшов справжню
 * проблему з доступністю.
 */

/** Комбобокс (категорія, область, місто, район): ввести запит і обрати варіант. */
export async function pickCombobox(page: Page, label: string, option: string): Promise<void> {
  const input = page.getByLabel(label, { exact: true });
  await input.click();
  await input.fill(option);
  await page.getByRole("option", { name: option, exact: false }).first().click();
  // Обране значення осідає в самому інпуті — доки цього не сталося, форма ще
  // не знає про вибір, і наступний крок тесту працював би з порожнім полем.
  await expect(input).toHaveValue(new RegExp(escapeRegExp(option)));
}

/**
 * Мультиселект (стан товару, категорійні `filter_enum_*`): додати одне значення.
 *
 * Від `pickCombobox` відрізняється кінцевою перевіркою: обране тут осідає не в
 * самому інпуті, а окремими чипами поруч — інпут лишається порожнім, щоб у
 * нього можна було одразу набирати наступне значення. Викликати кілька разів
 * поспіль — нормальний спосіб обрати кілька.
 */
export async function pickMultiSelect(page: Page, label: string, option: string): Promise<void> {
  const input = page.getByLabel(label, { exact: true });
  await input.click();
  // Посимвольно, а не `fill`: список фільтрується на кожному натисканні, і
  // миттєва підстановка всього рядка встигає розминутися з перемальовуванням —
  // тоді варіант, який уже підходить, ще не встиг з'явитися.
  await input.pressSequentially(option);
  const item = page.getByRole("option", { name: option, exact: false }).first();
  await expect(item).toBeVisible();
  await item.click();
  // Чип із назвою — єдина ознака, що форма прийняла вибір. Без цього очікування
  // наступний крок міг би читати ще не оновлений стан.
  await expect(page.getByText(option, { exact: true }).first()).toBeVisible();
}

/** Очистити комбобокс хрестиком. */
export async function clearCombobox(page: Page, label: string): Promise<void> {
  const input = page.getByLabel(label, { exact: true });
  await input.click();
  await page.keyboard.press("Control+a");
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Escape");
}

/**
 * Випадний список (валюта, періодичність, фільтр в історії).
 *
 * Приймає не лише сторінку, а й будь-який `Locator`: коли на сторінці два
 * однакових підписи (форма створення стеження над списком і форма редагування
 * в картці), єдиний спосіб влучити в потрібний — шукати всередині картки.
 *
 * ⚠️ Список варіантів Base UI відкриває **порталом у `<body>`**, тобто поза
 * тим самим `Locator`. Тому клік по полю йде в межах переданої області, а
 * вибір варіанта — по всій сторінці: інакше відкритий список просто не
 * знайшовся б.
 */
export async function pickSelect(
  scope: Page | Locator,
  label: string,
  option: string,
): Promise<void> {
  const field = scope.getByLabel(label, { exact: true });
  await field.click();
  await pageOf(scope).getByRole("option", { name: option, exact: true }).click();
}

/** Сторінка, якій належить область: у `Locator` вона лежить у `page()`. */
function pageOf(scope: Page | Locator): Page {
  return "page" in scope ? scope.page() : scope;
}

/**
 * Обіцянка, яка справджується, коли **Server Action відповів**.
 *
 * ⚠️ Ставиться **до** дії, а не після неї: інакше відповідь встигне приїхати
 * раніше, ніж її почнуть чекати, і очікування зависне до таймауту.
 *
 * ```ts
 * const saved = serverAction(page);
 * await page.getByRole("switch", { name: "…" }).click();
 * await saved;
 * ```
 *
 * 🔴 **Навіщо це взагалі.** Кнопки й перемикачі в картках малюють новий стан
 * **оптимістично** (`useOptimistic`), тобто екран міняється раніше, ніж
 * запит доїжджає до API. Тому «бейдж перемалювався» не означає «збережено»:
 * поки екшен у польоті, будь-яка навігація — `page.reload()`, `page.goto()` —
 * скасовує його разом зі сторінкою, і на сервері не лишається нічого. Тест
 * при цьому падає не там, де зламано, а на наступному твердженні, та ще й
 * через раз. Саме така гонка й зробила нестабільним
 * `watches.spec.ts` («перемикач призупиняє стеження»).
 *
 * Ловиться `POST` із заголовком `next-action`: у браузерній мережі Server
 * Action виглядає як POST на адресу поточної сторінки, а справжній
 * `PATCH /watches/{id}` іде вже з Node-процесу Next і звідси не видимий —
 * чекати на нього через `waitForResponse` неможливо в принципі.
 */
export function serverAction(page: Page): Promise<Response> {
  return page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      // Playwright віддає імена заголовків у нижньому регістрі.
      response.request().headers()["next-action"] !== undefined,
    { timeout: 30_000 },
  );
}

/**
 * Розгорнути секцію форми фільтра (акордеон).
 *
 * 🔴 **Навіщо.** Форма ділиться на згортані групи, і за замовчуванням
 * розгорнута рівно одна — «Що шукаємо» (`DEFAULT_OPEN_GROUPS` у
 * `components/filters/filter-form.tsx`). Панель згорнутої групи лишається в
 * DOM (так вимагає `react-hook-form`, див. `components/ui/accordion.tsx`),
 * але з атрибутом `hidden` — тобто `getByLabel(...)` її знаходить, а
 * `toBeVisible()` на ній падає. Саме на цьому падали тести, написані до
 * появи акордеона: вони йшли до поля, якого людина ще не розгорнула.
 *
 * Ідемпотентно: вже розгорнуту секцію не згортає (інакше виклик у другому
 * тесті поспіль ламав би перший). Стан читаємо з `aria-expanded` самого
 * тригера — його ставить примітив Base UI, а не наші класи.
 */
export async function expandSection(page: Page, name: string): Promise<void> {
  // Доступна назва тригера — заголовок **плюс** підпис під ним
  // (`AccordionTrigger` кладе обидва рядки всередину кнопки), тож шукати
  // можна лише за початком: `^Ціна` не зачепить «Коли писати про зниження
  // ціни», а просте входження підрядка — зачепило б.
  const trigger = page.getByRole("button", { name: new RegExp(`^${escapeRegExp(name)}`) });
  await expect(trigger).toBeVisible();
  if ((await trigger.getAttribute("aria-expanded")) === "true") {
    return;
  }
  await trigger.click();
  await expect(trigger).toHaveAttribute("aria-expanded", "true");
}

/** Тост від sonner: перевірити, що з'явився саме потрібний. */
export function toast(page: Page, text: string | RegExp): Locator {
  return page.getByText(text);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
