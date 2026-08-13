import type { ComboboxOption } from "@/components/form/combobox-field";
import type { CategoryRead } from "@/lib/api/types";

/**
 * Довідники OLX → варіанти для комбобокса.
 *
 * Гео приходить уже впорядкованим (бекенд сортує за українською абеткою), тому
 * тут лишається тільки перекласти поля. А от категорії потребують роботи: у
 * відповіді це **плоский список** із `parent_id`, і 2202 назви без контексту
 * нечитабельні — «Аксесуари» в дереві зустрічається щонайменше тричі.
 */

/** `{id, name}` → варіант списку. Порядок зберігається як прийшов. */
export function toOptions(items: readonly { id: number; name: string }[]): ComboboxOption[] {
  return items.map((item) => ({ value: String(item.id), label: item.name }));
}

/**
 * Категорії з шляхом предків у підказці: «Електроніка › Телефони та аксесуари».
 *
 * Шлях — це не прикраса, а те, що робить список придатним для пошуку: у
 * `ComboboxField` пошук іде і по назві, і по підказці, тож запит «телефони»
 * знаходить усі підкатегорії розділу, а не лише точний збіг назви.
 *
 * Порядок — за повним шляхом, щоб гілки дерева трималися купи. `localeCompare`
 * з `uk` тут доречний: у браузері й у Node 22 повна ICU, а на клієнті нам
 * потрібне саме людське впорядкування, а не порядок кодів символів.
 */
export function toCategoryOptions(categories: readonly CategoryRead[]): ComboboxOption[] {
  const byId = new Map(categories.map((category) => [category.id, category]));
  const parentOf = (category: CategoryRead): CategoryRead | undefined =>
    typeof category.parent_id === "number" ? byId.get(category.parent_id) : undefined;

  const paths = categories.map((category) => {
    const ancestors: string[] = [];
    // Обмеження глибини — не оптимізація, а страховка: дані чужі, і зациклений
    // `parent_id` не має вішати вкладку. У OLX рівнів чотири.
    let parent = parentOf(category);
    for (let depth = 0; parent && depth < 8; depth += 1) {
      ancestors.unshift(parent.name);
      parent = parentOf(parent);
    }
    return { category, ancestors };
  });

  paths.sort((a, b) =>
    [...a.ancestors, a.category.name]
      .join(" › ")
      .localeCompare([...b.ancestors, b.category.name].join(" › "), "uk"),
  );

  return paths.map(({ category, ancestors }) => ({
    value: String(category.id),
    label: category.name,
    hint: ancestors.join(" › ") || undefined,
  }));
}
