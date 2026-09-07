import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";

/**
 * Гортання «назад / далі» звичайними посиланнями.
 *
 * Спільне для всіх трьох розділів адмінки, бо в них один спосіб гортання й
 * **різні знання про кінець списку**: у користувачів і підозрілих є `total`, у
 * журналу його немає взагалі.
 *
 * 🔴 **`total` тут необов'язковий, і саме заради журналу.** `AdminAuditPage` не
 * віддає `count(*)` свідомо — журнал росте роками, і повний прохід по ньому на
 * кожне гортання коштував би дорожче за саму сторінку. Тому нумерації сторінок
 * тут немає ніде: вона вимагала б знати, скільки їх усього.
 *
 * ⚠️ **Остання сторінка рівно на `limit` дає одне зайве натискання в
 * порожнечу.** `has_more` виводиться з повноти сторінки, тож рівно повна
 * остання сторінка виглядає як «є ще». Це відомий компроміс; ламатися на
 * порожній сторінці не можна — вона показує чесне «далі нічого немає» і
 * кнопку «назад».
 */
export function OffsetPagination({
  label,
  pageSize,
  offset,
  shown,
  hasMore,
  total,
  hrefFor,
  previousLabel = "Назад",
  nextLabel = "Далі",
}: {
  /** Що саме гортаємо — для `aria-label` навігації. */
  label: string;
  pageSize: number;
  offset: number;
  /** Скільки рядків на поточній сторінці — з нього рахується «з X по Y». */
  shown: number;
  hasMore: boolean;
  /** Скільки всього; `undefined` — джерело не рахує підсумок (журнал). */
  total?: number;
  hrefFor: (offset: number) => string;
  previousLabel?: string;
  nextLabel?: string;
}) {
  // Одна сторінка й кінець списку — гортати нічого. Але сторінка з нульовим
  // зсувом і `has_more` кнопки потребує, тож перевіряємо обидві умови.
  if (offset === 0 && !hasMore) {
    return null;
  }
  const from = shown === 0 ? offset : offset + 1;
  const to = offset + shown;

  return (
    <nav aria-label={label} className="flex items-center gap-3">
      <ButtonLink
        variant="outline"
        size="sm"
        href={hrefFor(offset - pageSize)}
        aria-disabled={offset === 0}
        className={offset === 0 ? "pointer-events-none opacity-50" : undefined}
        tabIndex={offset === 0 ? -1 : undefined}
      >
        <ChevronLeftIcon aria-hidden data-icon="inline-start" />
        {previousLabel}
      </ButtonLink>

      <span className="text-muted-foreground mx-auto text-xs tabular-nums">
        {shown === 0 ? "тут порожньо" : `${from}–${to}`}
        {total === undefined ? null : ` з ${total.toLocaleString("uk-UA")}`}
      </span>

      <ButtonLink
        variant="outline"
        size="sm"
        href={hrefFor(offset + pageSize)}
        aria-disabled={!hasMore}
        className={hasMore ? undefined : "pointer-events-none opacity-50"}
        tabIndex={hasMore ? undefined : -1}
      >
        {nextLabel}
        <ChevronRightIcon aria-hidden data-icon="inline-end" />
      </ButtonLink>
    </nav>
  );
}
