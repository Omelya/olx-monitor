import type { FieldErrors } from "react-hook-form";

/**
 * Текст помилки поля з `formState.errors`.
 *
 * RHF типізує `errors` як дерево з тим самим шрифтом, що й значення форми, а
 * поля тут адресуються рядком, тому дістаємо вручну — але без `any`.
 */
export function fieldErrorMessage(errors: FieldErrors, name: string): string | undefined {
  const entry: unknown = errors[name];
  if (typeof entry !== "object" || entry === null || !("message" in entry)) {
    return undefined;
  }
  const { message } = entry as { message?: unknown };
  return typeof message === "string" ? message : undefined;
}
