"use client";

import { TriangleAlertIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import type { CategoryFilterRead, FilterWarning } from "@/lib/api/types";
import { baseFilterName, filterLabel } from "@/lib/filters/category-params";

/**
 * `FilterRead.warnings` — людською мовою, у формі редагування.
 *
 * Бекенд рахує їх на кожне читання (`app/services/filter_values.py`), але до
 * цієї задачі їх ніхто не показував: `value_gone` жив у JSON, а людина бачила
 * фільтр, який мовчки нічого не знаходить. Тобто рівно та тиха відмова, проти
 * якої вся хвиля задач, — просто на один шар вище.
 *
 * ## Інтонація: підказка, а не помилка
 *
 * Прецедент у проєкті вже є — `failure: "no_channel"` в історії сповіщень
 * (`history/notification-card.tsx`): це не збій сервісу, тому показується
 * приглушеною врізкою з дією, а не червоним `bg-destructive`. Тут те саме:
 * фільтр **робочий**, `params` недоторкані, воркер його перевіряє — змінився
 * OLX. Червоне тут брехало б про стан і підказувало б, що щось зламали ми.
 *
 * Але й звичайним `InfoNote` це бути не може: на відміну від «параметри, яких
 * немає у формі», тут від людини **чекають дії**. Тому середній регістр —
 * приглушений фон із рамкою й іконкою уваги.
 *
 * ## Текст каже рівно три речі
 *
 * 1. **що зникло** — лейблом, не сирим `solid_fuel`: «Опалення: Твердопаливне»;
 * 2. **що це означає** — фільтр працює, але ця умова більше нічого не знайде
 *    (OLX на невідоме значення відповідає 200 і порожньою видачею);
 * 3. **що з цим робити** — обрати нове значення поруч або прибрати умову.
 *
 * Лейбли дає сам бекенд (`value_label` / `param_label`), і це не дублювання
 * довідника: зниклого значення в довіднику категорії вже **немає** — власне
 * тому попередження й існує, — тож знайти його назву фронтенд не може в
 * принципі. Пам'ятає її словник перекладу (`app/olx/labels.py`), який живе
 * окремо від відповіді OLX. Перекладу немає — лишається сире значення: гірше за
 * назву, але незрівнянно краще за приховане попередження.
 *
 * ⚠️ Кнопка «Прибрати умову» чистить **поле форми**, а не `params` на бекенді.
 * Збережеться це лише разом із рештою форми, коли людина натисне «Зберегти
 * зміни», — тобто видалення лишається її свідомим вибором. Тихо викидати
 * значення на бекенді не можна: це розширило б чужу підписку (підписався на
 * дизельні BMW — отримав усі).
 */
export function FilterWarnings({
  warnings,
  filters,
  onClear,
}: {
  warnings: readonly FilterWarning[];
  /** Довідник категорії — з нього лейбли. Порожній, поки він їде. */
  filters: readonly CategoryFilterRead[];
  /** Прибрати умову з форми — чистить поле, зберігає людина. */
  onClear: (warning: FilterWarning) => void;
}) {
  if (warnings.length === 0) {
    return null;
  }

  return (
    <ul className="space-y-2" data-testid="filter-warnings">
      {warnings.map((warning) => (
        <FilterWarningNote
          key={`${warning.param}:${warning.value}`}
          warning={warning}
          filters={filters}
          onClear={onClear}
        />
      ))}
    </ul>
  );
}

function FilterWarningNote({
  warning,
  filters,
  onClear,
}: {
  warning: FilterWarning;
  filters: readonly CategoryFilterRead[];
  onClear: (warning: FilterWarning) => void | null;
}) {
  const known = filters.find((filter) => filter.name === baseFilterName(warning.param));
  // Назву зниклого значення дає бекенд (`value_label`), і шукати її в довіднику
  // категорії було б марно: значення зникло саме звідти — власне тому
  // попередження й існує. Словник перекладу його ще пам'ятає, тому людина
  // бачить «Твердопаливне», а не `solid_fuel`.
  const valueText = warning.value_label ?? warning.value;
  const fieldText = warning.param_label ?? (known ? filterLabel(known) : warning.param);

  return (
    <li className="bg-muted/60 flex flex-col gap-2 rounded-lg border px-3 py-2.5 text-xs leading-relaxed sm:flex-row sm:items-start sm:justify-between sm:gap-4">
      <p className="text-muted-foreground flex items-start gap-2">
        <TriangleAlertIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
        <span>
          OLX більше не має значення «{valueText}» у фільтрі «{fieldText}». Фільтр працює й
          зберігається як є, але саме ця умова вже нічого не знайде — оберіть нове значення нижче
          або приберіть умову.
        </span>
      </p>
      {known ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="shrink-0 self-start"
          onClick={() => onClear(warning)}
        >
          Прибрати умову
        </Button>
      ) : null}
    </li>
  );
}
