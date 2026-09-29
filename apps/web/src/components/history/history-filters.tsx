import Link from "next/link";

import { FilterSelect, type FilterOption } from "@/components/history/filter-select";
import type { FilterRead } from "@/lib/api/types";
import {
  activeListingTypeId,
  activeViewId,
  filterHref,
  HISTORY_VIEWS,
  LISTING_TYPE_TABS,
  listingTypeHref,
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
  const activeType = activeListingTypeId(query);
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
        Вкладки по типу оголошення — **окремий ряд і навмисно інший вигляд**,
        ніж чипси під ними. Це друга вісь: чипси відбирають події («Ціна
        впала»), вкладки — товар («Авто»), і вони поєднуються, а не
        замінюють одна одну. Однаковими пігулками в двох рядах вони читалися б
        як один набір, з якого можна вибрати лише щось одне, — тобто рівно
        навпаки до того, як воно працює. Тому тут підкреслення, а не заливка.

        Свій `aria-label`, відмінний від «Зрізи історії»: у читалці екрана два
        безіменні `nav` поспіль нерозрізненні, а тестам потрібно, за що
        зачепитися.
      */}
      <nav aria-label="Типи оголошень">
        <ul className="-mx-4 flex gap-1 overflow-x-auto border-b px-4 max-sm:[scrollbar-width:none]">
          {LISTING_TYPE_TABS.map((tab) => (
            <li key={tab.id}>
              <Link
                href={listingTypeHref(query, tab.listingType)}
                aria-current={activeType === tab.id ? "page" : undefined}
                className={cn(
                  "focus-visible:ring-ring -mb-px inline-flex h-9 items-center border-b-2 px-3 text-sm font-medium whitespace-nowrap transition-colors focus-visible:ring-3 focus-visible:outline-none",
                  activeType === tab.id
                    ? "border-primary text-foreground"
                    : "text-muted-foreground hover:border-muted-foreground/40 hover:text-foreground border-transparent",
                )}
              >
                {tab.label}
              </Link>
            </li>
          ))}
        </ul>
      </nav>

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
