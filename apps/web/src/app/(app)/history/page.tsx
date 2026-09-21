import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { HistoryEmptyState } from "@/components/history/history-empty-state";
import { HistoryFilters } from "@/components/history/history-filters";
import { HistoryPagination } from "@/components/history/history-pagination";
import { NotificationCard } from "@/components/history/notification-card";
import { pageTitle } from "@/lib/brand";
import { listChannels } from "@/lib/channels/data";
import { listFilters } from "@/lib/filters/data";
import { listNotifications } from "@/lib/notifications/data";
import { isNarrowed, parseHistoryQuery, type SearchParams } from "@/lib/notifications/params";

export const metadata: Metadata = { title: pageTitle("Історія") };

// Історія залежить від користувача й від стану оголошень на OLX — кешувати нема чого.
export const dynamic = "force-dynamic";

export default async function HistoryPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const query = parseHistoryQuery(await searchParams);
  // Фільтри потрібні для селектора незалежно від того, чи є сповіщення, —
  // тож обидва запити йдуть паралельно, а не один за одним.
  const [page, filters] = await Promise.all([listNotifications(query), listFilters()]);

  if (!page.ok) {
    return <ApiErrorState failure={page.failure} title="Не вдалося завантажити історію" />;
  }
  if (!filters.ok) {
    return <ApiErrorState failure={filters.failure} title="Не вдалося завантажити фільтри" />;
  }

  const { items, total, has_more: hasMore } = page.data;
  // Зсув за межі історії (закладка на стару сторінку) — теж «нічого не
  // підійшло», а не «історія порожня»: пропонувати створити фільтр людині,
  // у якої тридцять сповіщень, було б безглуздо.
  const narrowed = isNarrowed(query) || query.offset > 0;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Історія</h1>
        {/*
          Підзаголовок каже, що рядок — це **оголошення**, а не подія: інакше
          згортання трьох падінь ціни в один рядок читалося б як утрачені
          сповіщення. Друге речення — де шукати решту.
        */}
        <p className="text-muted-foreground text-sm">
          Рядок на оголошення: остання зміна й що з ним стало потім. Якщо змін було більше, всі вони
          — на сторінці оголошення.
        </p>
      </div>

      {total > 0 || narrowed ? <HistoryFilters query={query} filters={filters.data} /> : null}

      {items.length === 0 ? (
        <EmptyState narrowed={narrowed} hasFilters={filters.data.length > 0} />
      ) : (
        <>
          <ul className="space-y-3">
            {items.map((item) => (
              <NotificationCard key={item.id} item={item} />
            ))}
          </ul>
          <HistoryPagination query={query} total={total} shown={items.length} hasMore={hasMore} />
        </>
      )}
    </div>
  );
}

/**
 * Порожній стан має пояснити **причину**, а для цього треба знати, чи
 * підключений Telegram. Канали питаємо лише тут: на непорожній історії цей
 * запит був би зайвим круговим рейсом на кожне відкриття сторінки.
 *
 * Зі звуженою вибіркою причина й так відома («нічого не підійшло»), тож і
 * питати нема чого.
 */
async function EmptyState({ narrowed, hasFilters }: { narrowed: boolean; hasFilters: boolean }) {
  if (narrowed || !hasFilters) {
    return <HistoryEmptyState narrowed={narrowed} hasFilters={hasFilters} hasChannel />;
  }
  const channels = await listChannels();
  const hasChannel = channels.ok && channels.data.some((channel) => channel.is_active);
  return <HistoryEmptyState narrowed={false} hasFilters hasChannel={hasChannel} />;
}
