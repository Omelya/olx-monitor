import { ArrowLeftIcon, PencilIcon } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ApiErrorState } from "@/components/api-error-state";
import { ListingFeed } from "@/components/filters/listing-feed";
import { ListingsEmptyState } from "@/components/filters/listings-empty-state";
import { Badge } from "@/components/ui/badge";
import { hasCategoryParams } from "@/lib/filters/category-params";
import {
  categoryFilterLabels,
  filterLocationNames,
  getFilter,
  listFilterListings,
} from "@/lib/filters/data";
import { summarizeParams } from "@/lib/filters/params";
import { FILTERS_ROUTE, filterRoute } from "@/lib/routes";

export const metadata: Metadata = { title: "Оголошення фільтра — OLX Monitor" };

// Стрічка залежить від користувача й поповнюється воркером — кешувати нема чого.
export const dynamic = "force-dynamic";

/**
 * Усе, що знайшов один фільтр, — найсвіжіше згори.
 *
 * **Перша порція рендериться на сервері**, як і решта сторінок: людина бачить
 * оголошення одразу, без миготіння скелетом і без залежності від JS. Наступні
 * порції довантажує `ListingFeed` через власний Route Handler
 * (`app/api/filters/[id]/listings/route.ts`) — у бекенд браузер ходити не
 * може, токен лежить у httpOnly-куці.
 *
 * Шапка показує, **чий це фільтр**: назву й зведення умов тими самими
 * ярликами, що й у списку фільтрів. Без них стрічка була б безіменним списком
 * оголошень, у якому неможливо зрозуміти, чому саме вони тут.
 */
export default async function FilterListingsPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const filterId = Number(id);
  if (!Number.isSafeInteger(filterId) || filterId < 1) {
    notFound();
  }

  // Фільтр і перша порція — паралельно: стрічка не залежить від шапки, і
  // чекати одне на одне їм нема чого.
  const [filterResult, pageResult] = await Promise.all([
    getFilter(filterId),
    listFilterListings(filterId),
  ]);

  if (!filterResult.ok) {
    // Чужий фільтр бекенд віддає як 404 — так само, як неіснуючий.
    if (filterResult.failure.status === 404) {
      notFound();
    }
    return <ApiErrorState failure={filterResult.failure} title="Не вдалося завантажити фільтр" />;
  }
  if (!pageResult.ok) {
    if (pageResult.failure.status === 404) {
      notFound();
    }
    return <ApiErrorState failure={pageResult.failure} title="Не вдалося завантажити оголошення" />;
  }

  const filter = filterResult.data;
  // Довідники — рівно ті самі, що й у списку фільтрів, і рівно з тієї ж
  // причини: без них ярлики показували б сирі імена OLX і `#id`.
  const [labels, locationNames] = await Promise.all([
    categoryFilterLabels(
      hasCategoryParams(filter.params) && typeof filter.params.category_id === "number"
        ? [filter.params.category_id]
        : [],
    ),
    filterLocationNames([filter]),
  ]);
  const summary = summarizeParams(filter.params, labels, locationNames);
  const { items, next_cursor: nextCursor } = pageResult.data;

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <Link
          href={FILTERS_ROUTE}
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm text-sm focus-visible:ring-3 focus-visible:outline-none"
        >
          <ArrowLeftIcon aria-hidden className="size-4" />
          До списку
        </Link>

        <div className="flex items-start gap-3">
          <h1 className="font-heading mr-auto text-2xl font-semibold tracking-tight break-words">
            {filter.name}
          </h1>
          <Link
            href={filterRoute(filter.id)}
            aria-label={`Редагувати фільтр «${filter.name}»`}
            className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex size-8 shrink-0 items-center justify-center rounded-lg focus-visible:ring-3 focus-visible:outline-none"
          >
            <PencilIcon aria-hidden className="size-4" />
          </Link>
        </div>

        {summary.length > 0 ? (
          <ul className="flex flex-wrap gap-1.5">
            {summary.map((item) => (
              <li key={item.label}>
                <Badge variant="outline" className="max-w-52 justify-start gap-1">
                  <span className="text-muted-foreground truncate">{item.label}:</span>
                  <span className="min-w-0 truncate">{item.value}</span>
                </Badge>
              </li>
            ))}
          </ul>
        ) : null}
      </div>

      {items.length === 0 ? (
        <ListingsEmptyState filterId={filter.id} isActive={filter.is_active} />
      ) : (
        <ListingFeed filterId={filter.id} initialItems={items} initialCursor={nextCursor ?? null} />
      )}
    </div>
  );
}
