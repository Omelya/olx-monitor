"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ListingCard } from "@/components/filters/listing-card";
import { Button } from "@/components/ui/button";
import type { FilterListingRead } from "@/lib/api/types";
import type { FilterListingsResult } from "@/lib/filters/listings-contract";
import { useListView } from "@/lib/listings/view-context";
import { cn } from "@/lib/utils";

/**
 * Стрічка оголошень фільтра з підвантаженням при гортанні.
 *
 * **Перша порція приходить із сервера пропсами**, а не запитом з ефекту: це
 * звичайний серверний рендер, як на решті сторінок, тож стрічка видима одразу
 * і без JS. Клієнтським цей компонент став рівно заради другої й наступних
 * порцій.
 *
 * ⚠️ **Кнопка «Завантажити ще» — не запасний варіант, а сам механізм.**
 * Спостерігач не робить нічого свого: він натискає ту саму кнопку, коли вона
 * доїжджає до низу екрана. Чистий інфініт-скрол недосяжний з клавіатури й зі
 * скрінрідера (немає елемента, на який можна перейти й дізнатися, що список
 * продовжується) і не працює без JS узагалі; кнопка, яку іноді натискають за
 * людину, лишає обидва способи робочими й не роздвоює логіку завантаження.
 *
 * **Дублі неможливі за побудовою.** Наступну порцію визначає непрозорий курсор
 * від бекенду, а не номер сторінки: `offset` зсувався б щоразу, коли воркер
 * дописує свіжий збіг **згори** стрічки. Плюс `loadingRef` — запит іде рівно
 * один: спостерігач і людина легко натискають кнопку одночасно.
 */
export function ListingFeed({
  filterId,
  initialItems,
  initialCursor,
}: {
  filterId: number;
  initialItems: FilterListingRead[];
  /** Курсор на другу порцію. `null` — стрічка скінчилася на першій. */
  initialCursor: string | null;
}) {
  // Вигляд береться з контексту, а не з пропса, щоб стрічка й перемикач
  // перемальовувалися з одного значення в одному кадрі
  // (`lib/listings/view-context.tsx`).
  const { view } = useListView();
  const [items, setItems] = useState(initialItems);
  const [cursor, setCursor] = useState(initialCursor);
  const [isLoading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Захист від подвійного запиту живе в ref, а не в стані: `isLoading`
  // оновиться лише до наступного рендеру, а спостерігач може смикнути кнопку
  // в тому ж кадрі, що й людина.
  const loadingRef = useRef(false);

  const loadMore = useCallback(async () => {
    if (loadingRef.current || cursor === null) {
      return;
    }
    loadingRef.current = true;
    setLoading(true);
    setError(null);

    try {
      const response = await fetch(
        `/api/filters/${filterId}/listings?cursor=${encodeURIComponent(cursor)}`,
        { cache: "no-store" },
      );
      const body = (await response.json()) as FilterListingsResult;
      if (!body.ok) {
        setError(body.message);
        return;
      }
      // Курсор описує **місце** в порядку, а не номер рядка, тож порції не
      // перетинаються навіть коли воркер дописав щось згори між запитами.
      setItems((previous) => [...previous, ...body.items]);
      setCursor(body.nextCursor);
    } catch {
      setError("Не вдалося завантажити ще. Перевірте з'єднання.");
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }, [cursor, filterId]);

  const buttonRef = useRef<HTMLButtonElement>(null);

  /**
   * Спостерігач за кнопкою: щойно вона з'явилася в полі зору — натиснути.
   *
   * `rootMargin` піднімає межу спрацювання на екран угору, щоб наступна порція
   * встигала приїхати до того, як людина догортає до кінця. Ефект
   * перепідписується на кожну зміну `loadMore` (тобто на кожен новий курсор) —
   * так спостерігач ніколи не тримає застарілого замикання.
   *
   * ⚠️ **Після помилки спостерігач мовчить.** Кнопка лишається на екрані, тож
   * без цієї умови невдалий запит одразу ж повторювався б сам — і так по колу,
   * поки бекенд лежить. Повторити після збою може тільки людина, натиснувши
   * «Спробувати ще раз»; успішна спроба скидає `error` і повертає автоматику.
   */
  useEffect(() => {
    const button = buttonRef.current;
    // Кнопки немає — стрічка скінчилася, спостерігати нема за чим.
    if (!button || cursor === null || error !== null) {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void loadMore();
        }
      },
      { rootMargin: "300px" },
    );
    observer.observe(button);
    return () => observer.disconnect();
  }, [cursor, error, loadMore]);

  return (
    <div className="space-y-4">
      {/*
        `aria-busy` замість перемальовування списку: скрінрідер має почути, що
        внизу щось довантажується, але вже прочитані картки при цьому не мають
        зачитуватися заново.
      */}
      <ul
        className={cn(view === "grid" ? "grid grid-cols-2 gap-3 lg:grid-cols-3" : "space-y-3")}
        aria-busy={isLoading}
      >
        {items.map((item) => (
          <ListingCard key={item.id} item={item} view={view} />
        ))}
      </ul>

      {error ? (
        <p
          role="alert"
          className="border-destructive/30 bg-destructive/5 text-muted-foreground rounded-xl border px-4 py-3 text-sm"
        >
          {error}
        </p>
      ) : null}

      <div className="flex flex-col items-center gap-2 pb-2">
        {cursor === null ? (
          <p className="text-muted-foreground text-sm">Це все, що знайшов цей фільтр.</p>
        ) : (
          <Button
            ref={buttonRef}
            variant="outline"
            onClick={() => void loadMore()}
            disabled={isLoading}
          >
            {isLoading ? "Завантажую…" : error ? "Спробувати ще раз" : "Завантажити ще"}
          </Button>
        )}
      </div>
    </div>
  );
}
