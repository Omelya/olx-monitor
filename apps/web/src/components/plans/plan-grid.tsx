import { Badge } from "@/components/ui/badge";
import type { PlanRead } from "@/lib/api/types";
import { formatCheckInterval } from "@/lib/format";
import { CURRENT_PLAN_MARK, isCurrentPlan, planAxes, planLabel } from "@/lib/plans/contract";
import { cn } from "@/lib/utils";

/**
 * Сітка полиць: усе, що буває, поруч — щоб різницю було видно, а не вичитано.
 *
 * Полиці малюються **в тому порядку, у якому їх дав API** (`free`, потім
 * `paid` — від меншої до більшої). Ні сортування, ні фільтрації тут немає
 * навмисно: див. докстрінг `readPlans()`.
 *
 * Чисел у цьому файлі немає жодного — усі чотири осі приходять із `PlanRead`.
 * Секунди перекладає `formatCheckInterval` із `lib/format.ts` (той самий, що
 * пише «кожні 6 годин» у формі фільтра), а не власний форматувальник: третій
 * переклад тих самих секунд розійшовся б із двома наявними першою ж правкою.
 *
 * `current` — назва полиці людини або `undefined`, якщо профіль не прочитався
 * чи людина не залогінена. `undefined` не позначає жодної картки: сторінка
 * публічна, і гість тут — звичайний випадок, а не помилка.
 */
export function PlanGrid({
  plans,
  current,
}: {
  plans: readonly PlanRead[];
  current: string | undefined;
}) {
  return (
    <ul className="grid gap-4 sm:grid-cols-2">
      {plans.map((plan) => {
        const mine = isCurrentPlan(plan.name, current);
        return (
          <li
            key={plan.name}
            // Підсвітка «ви тут» — рамкою й ледь помітним фоном, тим самим
            // способом, що й обраний варіант у формах (`ui/field.tsx`).
            className={cn(
              "bg-card rounded-xl border p-4",
              mine && "border-primary/30 bg-primary/5 dark:border-primary/20 dark:bg-primary/10",
            )}
          >
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-heading font-medium">{planLabel(plan.name)}</h2>
              {mine ? <Badge variant="secondary">{CURRENT_PLAN_MARK}</Badge> : null}
            </div>

            <dl className="mt-4 space-y-2 text-sm">
              {planAxes(plan).map(({ key, label, seconds, text }) => (
                <div key={key} className="flex items-baseline justify-between gap-3">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="text-right font-medium">
                    {seconds === undefined ? text : formatCheckInterval(seconds)}
                  </dd>
                </div>
              ))}
            </dl>
          </li>
        );
      })}
    </ul>
  );
}
