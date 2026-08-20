/**
 * Резолвер імпортів для `node --test`: `@/…` і відсутні розширення.
 *
 * Юніт-тести тут ходять через вбудований тест-раннер Node (`node --test`) і
 * його ж стирання типів — щоб перевірка чистих функцій не тягла в застосунок
 * ще один тестовий фреймворк із власним конфігом і трансформом. Ціна цього
 * рішення — рівно цей файл: Node не читає `paths` із `tsconfig.json` і не
 * домислює розширення, а код застосунку пишеться під бандлер Next і має право
 * не знати про Node.
 *
 * Обидва правила — суто механічні:
 *
 * 1. `@/lib/foo` → `<src>/lib/foo.ts` (той самий аліас, що в `tsconfig.json`);
 * 2. `./category-params` → `./category-params.ts`.
 *
 * Тестувати так можна **чисті модулі**: ті, що не тягнуть React, Next чи
 * `server-only`. Для решти є e2e — і межа проходить саме тут навмисно.
 */

import { existsSync } from "node:fs";
import { dirname, resolve as resolvePath } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const SRC = resolvePath(dirname(fileURLToPath(import.meta.url)), "../src");

/** Шлях як є, а якщо такого файлу немає — з розширенням, яке існує. */
function withExtension(path) {
  if (existsSync(path)) {
    return path;
  }
  for (const suffix of [".ts", ".tsx", "/index.ts"]) {
    if (existsSync(path + suffix)) {
      return path + suffix;
    }
  }
  // Хай далі впаде сам Node: його повідомлення точніше за будь-яке наше.
  return path;
}

export async function resolve(specifier, context, nextResolve) {
  if (specifier.startsWith("@/")) {
    const path = withExtension(resolvePath(SRC, specifier.slice(2)));
    return nextResolve(pathToFileURL(path).href, context);
  }
  if (specifier.startsWith(".") && context.parentURL?.startsWith("file:")) {
    const path = withExtension(resolvePath(dirname(fileURLToPath(context.parentURL)), specifier));
    return nextResolve(pathToFileURL(path).href, context);
  }
  return nextResolve(specifier, context);
}
