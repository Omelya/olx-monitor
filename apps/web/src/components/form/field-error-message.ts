import type { FieldErrors } from "react-hook-form";

/**
 * Текст помилки поля з `formState.errors`.
 *
 * RHF типізує `errors` як дерево з тим самим шрифтом, що й значення форми, а
 * поля тут адресуються рядком, тому дістаємо вручну — але без `any`.
 *
 * Шлях розбирається так само, як це робить сам RHF: крапка — це вкладеність
 * (`extras.filter_float_total_area:from` → `errors.extras["…:from"]`). Двокрапка
 * роздільником **не** є, і це важливо: саме так виглядають ключі діапазонів
 * категорійних фільтрів OLX.
 */
export function fieldErrorMessage(errors: FieldErrors, name: string): string | undefined {
  let node: unknown = errors;
  for (const segment of name.split(".")) {
    if (typeof node !== "object" || node === null) {
      return undefined;
    }
    node = (node as Record<string, unknown>)[segment];
  }
  if (typeof node !== "object" || node === null || !("message" in node)) {
    return undefined;
  }
  const { message } = node as { message?: unknown };
  return typeof message === "string" ? message : undefined;
}
