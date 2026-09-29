import { GaugeIcon, TrendingDownIcon } from "lucide-react";

import type { NotificationVersion } from "@/lib/api/types";
import {
  buildMileageSeries,
  formatMileage,
  mileageChangeTone,
  mileageDirection,
  mileageSeriesText,
  shouldRenderMileage,
} from "@/lib/listings/mileage";

/**
 * Ряд пробігу оголошення — як він змінювався, поки ми за ним стежили.
 *
 * 🔴 **Чому це не графік.** Зліпок почав тримати пробіг лише з міграції
 * `b8e2d4a71f39`, тож відновити ряд заднім числом нема з чого: для кожного
 * оголошення, відомого до релізу, точка буде рівно одна. Порожній або плаский
 * графік на цьому місці читався б як «пробіг не змінювався» — твердження, якого
 * ми зробити не можемо. Тому тут перелік точок із датами і явний рядок про те,
 * відколи ведеться спостереження: він каже рівно те, що ми знаємо.
 *
 * ⚠️ **Умови «показувати чи ні» в цьому файлі немає** — вона в
 * `shouldRenderMileage` (`lib/listings/mileage.ts`), під юніт-тестом, поряд з
 * рештою рішень фічі. Той самий поділ, що в панелі авто: у JSX лишається сама
 * розкладка. Блоку немає зовсім там, де пробігу немає, — тобто в переважній
 * більшості категорій: заголовок «Пробіг» над порожнечею в оголошенні про
 * квартиру це рівно та сама скарга, що закрила задача #1055.
 */
export function MileageSeries({
  versions,
  formatDate,
}: {
  versions: readonly (NotificationVersion | null | undefined)[];
  formatDate: (iso: string) => string;
}) {
  const series = buildMileageSeries(
    versions.filter((version): version is NotificationVersion => Boolean(version)),
  );
  if (!shouldRenderMileage(series)) return null;

  const summary = mileageSeriesText(series, formatDate);

  return (
    <section
      aria-labelledby="mileage-series-heading"
      className="bg-card rounded-lg border p-4 shadow-xs"
    >
      <h2
        id="mileage-series-heading"
        className="flex items-center gap-2 text-sm font-semibold tracking-tight"
      >
        <GaugeIcon aria-hidden className="size-4" />
        Пробіг
        {/*
          🔴 Позначка падіння стоїть на заголовку, а не лише всередині ряду:
          це найсильніше, що блок уміє сказати, і воно не має ховатися серед
          дат. Слово «скручено» тут відсутнє навмисно — ми показуємо факт,
          висновок лишається людині (`mileageChangeText`).
        */}
        {series.hasDrop ? (
          <span className="text-warning inline-flex items-center gap-1 text-xs font-medium">
            <TrendingDownIcon aria-hidden className="size-3.5" />
            Був нижчим, ніж раніше
          </span>
        ) : null}
      </h2>

      {summary ? <p className="text-muted-foreground mt-2 text-sm">{summary}</p> : null}

      <ol className="mt-3 space-y-1.5">
        {series.points.map((point, index) => {
          const before = index > 0 ? series.points[index - 1] : undefined;
          const tone = before ? mileageChangeTone(before.thou, point.thou) : "neutral";
          const direction = before ? mileageDirection(before.thou, point.thou) : "same";

          return (
            <li
              key={`${point.capturedAt}-${point.thou}`}
              className="flex flex-wrap items-baseline gap-x-2 text-sm"
            >
              <span className="text-muted-foreground text-xs tabular-nums">
                {formatDate(point.capturedAt)}
              </span>
              <span className={tone === "warning" ? "text-warning font-medium" : "font-medium"}>
                {formatMileage(point.thou)}
              </span>
              {direction === "down" ? (
                <TrendingDownIcon aria-hidden className="text-warning size-3.5 self-center" />
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
