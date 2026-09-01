import Link from "next/link";

import { FilterSelect, type FilterOption } from "@/components/history/filter-select";
import type { FilterRead } from "@/lib/api/types";
import {
  activeViewId,
  filterHref,
  HISTORY_VIEWS,
  viewHref,
  type HistoryQuery,
} from "@/lib/notifications/params";
import { cn } from "@/lib/utils";

/**
 * Фільтри над списком: чипси станів і вибір фільтра.
 *
 * Чипси — звичайні посилання, а не кнопки: стан розділу живе в URL, тож він
 * переживає перезавантаження, працює «назад» і його можна переслати. Тому й
 * серверний компонент — жодного React-стану тут немає.
 */
export function HistoryFilters({ query, filters }: { query: HistoryQuery; filters: FilterRead[] }) {
  const active = activeViewId(query);
  const options: FilterOption[] = [
    { value: "all", label: "Усі фільтри", href: filterHref(query, null) },
    ...filters.map((filter) => ({
      value: String(filter.id),
      label: filter.name,
      href: filterHref(query, filter.id),
    })),
  ];

  return (
    <div className="space-y-3">
      {/*
        Від'ємні поля — щоб на телефоні прокрутка чипсів ішла від краю екрана.

        `nav` з підписом, а не голий `ul`: це набір посилань, що змінюють
        вибірку, і без імені він у читалці екрана нічим не відрізняється від
        списку карток під ним. Заразом підпис дає тестам, за що зачепитися, —
        значок «В архіві» в картці й чипс «В архіві» над нею інакше
        нерозрізненні.
      */}
      <nav aria-label="Зрізи історії">
        <ul className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 max-sm:[scrollbar-width:none]">
          {HISTORY_VIEWS.map((view) => (
            <li key={view.id}>
              <Link
                href={viewHref(query, view)}
                aria-current={active === view.id ? "true" : undefined}
                className={cn(
                  "focus-visible:ring-ring inline-flex h-8 items-center rounded-4xl border px-3 text-xs font-medium whitespace-nowrap transition-colors focus-visible:ring-3 focus-visible:outline-none",
                  active === view.id
                    ? "bg-primary text-primary-foreground border-transparent"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {view.label}
              </Link>
            </li>
          ))}
        </ul>
      </nav>

      {filters.length > 0 ? (
        <FilterSelect options={options} value={query.filterId ? String(query.filterId) : "all"} />
      ) : null}
    </div>
  );
}
