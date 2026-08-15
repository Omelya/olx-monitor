import { expect, type Locator, type Page } from "@playwright/test";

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

/** Очистити комбобокс хрестиком. */
export async function clearCombobox(page: Page, label: string): Promise<void> {
  const input = page.getByLabel(label, { exact: true });
  await input.click();
  await page.keyboard.press("Control+a");
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Escape");
}

/** Випадний список (валюта, періодичність, фільтр в історії). */
export async function pickSelect(page: Page, label: string, option: string): Promise<void> {
  await page.getByLabel(label, { exact: true }).click();
  await page.getByRole("option", { name: option, exact: true }).click();
}

/** Тост від sonner: перевірити, що з'явився саме потрібний. */
export function toast(page: Page, text: string | RegExp): Locator {
  return page.getByText(text);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
