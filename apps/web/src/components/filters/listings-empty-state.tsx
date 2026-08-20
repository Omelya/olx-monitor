import { RadarIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { filterRoute } from "@/lib/routes";

/**
 * Порожня стрічка — **норма, а не помилка**, і текст тут саме про це.
 *
 * Найчастіше сюди потрапляє щойно створений фільтр: перший прохід воркера
 * лише засіває `filter_matches` і навмисно нічого не шле (див.
 * `app/services/polling.py`), тож «нічого не знайшов» — очікуваний стан
 * перших хвилин, а не привід лякати людину.
 *
 * Вимкнений фільтр — окрема причина того самого порожнього екрана, і мовчати
 * про неї не можна: інакше людина чекала б знахідок від фільтра, який не
 * перевіряється.
 */
export function ListingsEmptyState({
  filterId,
  isActive,
}: {
  filterId: number;
  isActive: boolean;
}) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      <RadarIcon aria-hidden className="text-muted-foreground size-10" />
      <div className="space-y-1">
        <h2 className="font-heading text-lg font-medium">Ще нічого не знайшов</h2>
        <p className="text-muted-foreground mx-auto max-w-md text-sm">
          {isActive
            ? "Фільтр працює — оголошення з'являться тут, щойно на OLX вийде щось відповідне. Якщо фільтр створено щойно, дайте йому кілька хвилин на перший прохід."
            : "Фільтр вимкнено, тож нових оголошень він не шукає. Увімкніть його у списку фільтрів — і стрічка почне наповнюватися."}
        </p>
      </div>
      <ButtonLink variant="outline" href={filterRoute(filterId)}>
        Змінити умови пошуку
      </ButtonLink>
    </div>
  );
}
