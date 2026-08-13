"use client";

import { useMemo } from "react";

import { ComboboxField } from "@/components/form/combobox-field";
import { TextField } from "@/components/form/text-field";
import { useCategories } from "@/lib/dictionaries/client";
import { toCategoryOptions } from "@/lib/dictionaries/options";

/**
 * Селект категорії OLX — 2202 вузли з пошуком.
 *
 * Дерево показане плоским списком, де під кожною назвою стоїть шлях предків
 * («Електроніка › Телефони та аксесуари»). Вкладене меню на чотири рівні тут
 * було б гіршим: назви в OLX повторюються між гілками, і саме шлях відрізняє
 * «Аксесуари» для телефонів від «Аксесуарів» для авто. Пошук іде і по назві, і
 * по шляху, тож «телефон» знаходить усю гілку.
 *
 * Якщо довідник не приїхав, на місці селекта — поле для id. Категорія
 * практично завжди має приїхати: її снімок закомічений у репозиторії, і 503
 * тут означає, що зламався і снімок.
 */
export function CategoryField() {
  const categories = useCategories();
  const options = useMemo(() => toCategoryOptions(categories.items), [categories.items]);

  if (categories.error) {
    return (
      <TextField
        name="category_id"
        label="Категорія (ID)"
        inputMode="numeric"
        placeholder="85"
        description={`${categories.error} Ідентифікатор видно в адресі сторінки OLX.`}
      />
    );
  }

  return (
    <ComboboxField
      name="category_id"
      label="Категорія"
      options={options}
      placeholder="усі категорії"
      isLoading={categories.isLoading}
      description="Почніть вводити назву — знайде і за розділом, і за підкатегорією."
    />
  );
}
