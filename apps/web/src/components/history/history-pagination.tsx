import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { PAGE_SIZE, pageHref, type HistoryQuery } from "@/lib/notifications/params";

/**
 * Гортання сторінок звичайними посиланнями.
 *
 * Не «показати ще»: історія читається згори вниз, і кнопка, що дописує рядки,
 * вимагала б клієнтського стану, який не переживає ні перезавантаження, ні
 * кнопку «назад». Посилання ж лишається адресою конкретної сторінки.
 */
export function HistoryPagination({
  query,
  total,
  shown,
  hasMore,
}: {
  query: HistoryQuery;
  total: number;
  shown: number;
  hasMore: boolean;
}) {
  if (total <= PAGE_SIZE) {
    return null;
  }
  const from = query.offset + 1;
  const to = query.offset + shown;

  return (
    <nav aria-label="Сторінки історії" className="flex items-center gap-3">
      <ButtonLink
        variant="outline"
        href={pageHref(query, query.offset - PAGE_SIZE)}
        aria-disabled={query.offset === 0}
        className={query.offset === 0 ? "pointer-events-none opacity-50" : undefined}
        tabIndex={query.offset === 0 ? -1 : undefined}
      >
        <ChevronLeftIcon aria-hidden data-icon="inline-start" />
        <span className="max-sm:sr-only">Новіші</span>
      </ButtonLink>

      <span className="text-muted-foreground mx-auto text-xs">
        {from}–{to} з {total}
      </span>

      <ButtonLink
        variant="outline"
        href={pageHref(query, query.offset + PAGE_SIZE)}
        aria-disabled={!hasMore}
        className={!hasMore ? "pointer-events-none opacity-50" : undefined}
        tabIndex={hasMore ? undefined : -1}
      >
        <span className="max-sm:sr-only">Старіші</span>
        <ChevronRightIcon aria-hidden data-icon="inline-end" />
      </ButtonLink>
    </nav>
  );
}
