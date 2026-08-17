"use client";

import { ClockIcon, HistoryIcon, PencilIcon, TriangleAlertIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useOptimistic, useTransition } from "react";
import { toast } from "sonner";

import { DeleteFilterDialog } from "@/components/filters/delete-filter-dialog";
import { RelativeTime } from "@/components/relative-time";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import type { FilterRead } from "@/lib/api/types";
import { setFilterActiveAction } from "@/lib/filters/actions";
import type { CategoryFilterLabels } from "@/lib/filters/category-params";
import { summarizeParams } from "@/lib/filters/params";
import { formatCheckInterval, plural } from "@/lib/format";
import { LOGIN_ROUTE, filterRoute } from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Один фільтр у списку: назва, стисло параметри, коли перевірявся, перемикач
 * і видалення.
 *
 * Оптимістичний стан живе тут, а не в самому перемикачі, бо від нього залежить
 * вигляд усієї картки: вимкнений фільтр приглушений. Якби стан сидів усередині
 * тумблера, картка «наздоганяла» б його лише після відповіді сервера.
 */
export function FilterCard({
  filter,
  categoryFilterLabels,
}: {
  filter: FilterRead;
  /** Назви категорійних фільтрів; без них ярлики підписуються сирими іменами OLX. */
  categoryFilterLabels?: CategoryFilterLabels;
}) {
  const router = useRouter();
  const [isActive, setOptimisticActive] = useOptimistic(filter.is_active);
  const [pending, startTransition] = useTransition();
  const summary = summarizeParams(filter.params, categoryFilterLabels);
  // `warnings` у схемі необов'язкові (у моделі є default), тож розгортаємо їх
  // один раз тут, а не перевіряємо на кожному вживанні.
  const warningCount = filter.warnings?.length ?? 0;

  const toggle = (next: boolean) => {
    startTransition(async () => {
      // `useOptimistic` сам поверне тумблер назад, коли транзакція завершиться:
      // після вдалого запиту прийде справжнє значення з `revalidatePath`,
      // після невдалого — попереднє.
      setOptimisticActive(next);
      const result = await setFilterActiveAction(filter.id, next);
      if (result.ok) {
        return;
      }
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Найчастіша причина — ліміт одночасно активних фільтрів на бекенді.
      toast.error(result.message);
    });
  };

  return (
    <li className={cn("bg-card rounded-xl border p-4", !isActive && "opacity-60")}>
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="leading-snug font-medium">
            <Link
              href={filterRoute(filter.id)}
              className="focus-visible:ring-ring rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
            >
              {filter.name}
            </Link>
          </h3>

          {summary.length > 0 ? (
            <ul className="mt-2 flex flex-wrap gap-1.5">
              {summary.map((item) => (
                <li key={item.label}>
                  <Badge variant="outline" className="max-w-52 gap-1">
                    <span className="text-muted-foreground">{item.label}:</span>
                    <span className="truncate">{item.value}</span>
                  </Badge>
                </li>
              ))}
            </ul>
          ) : null}
        </div>

        <Switch
          checked={isActive}
          onCheckedChange={toggle}
          disabled={pending}
          aria-label={
            isActive ? `Вимкнути фільтр «${filter.name}»` : `Увімкнути фільтр «${filter.name}»`
          }
          className="shrink-0"
        />
      </div>

      <div className="text-muted-foreground mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        <span className="inline-flex items-center gap-1">
          <ClockIcon aria-hidden className="size-3.5" />
          {isActive ? formatCheckInterval(filter.check_interval_seconds) : "вимкнено"}
        </span>
        <span className="inline-flex items-center gap-1">
          <HistoryIcon aria-hidden className="size-3.5" />
          {filter.last_checked_at ? (
            <>
              перевірено <RelativeTime iso={filter.last_checked_at} />
            </>
          ) : (
            "ще не перевірявся"
          )}
        </span>

        {/*
          Позначка, а не текст: у списку немає ні місця на пояснення, ні поля,
          яким скористатися. Її робота — привести людину в форму, де попередження
          розписане повністю (`filter-warnings.tsx`). Не червона й тут: фільтр
          робочий, змінився OLX.
        */}
        {warningCount > 0 ? (
          <Link
            href={filterRoute(filter.id)}
            className="text-foreground inline-flex items-center gap-1 underline decoration-dotted underline-offset-2"
          >
            <TriangleAlertIcon aria-hidden className="size-3.5" />
            {/* «1 умова застаріла», «2 умови застаріли», «5 умов застаріло» —
                разом із дієсловом, бо воно узгоджується з числом так само. */}
            {warningCount === 1
              ? "умова застаріла"
              : `${warningCount} ${plural(
                  warningCount,
                  "умова застаріла",
                  "умови застаріли",
                  "умов застаріло",
                )}`}
          </Link>
        ) : null}

        <span className="ml-auto flex items-center gap-1">
          <Link
            href={filterRoute(filter.id)}
            aria-label={`Редагувати фільтр «${filter.name}»`}
            className="hover:text-foreground focus-visible:ring-ring inline-flex size-8 items-center justify-center rounded-lg focus-visible:ring-3 focus-visible:outline-none"
          >
            <PencilIcon aria-hidden className="size-4" />
          </Link>
          <DeleteFilterDialog filterId={filter.id} filterName={filter.name} />
        </span>
      </div>
    </li>
  );
}
