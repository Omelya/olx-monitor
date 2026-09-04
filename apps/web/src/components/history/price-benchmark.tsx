import { ScaleIcon, TrendingDownIcon, TrendingUpIcon, HelpCircleIcon } from "lucide-react";

import type { PriceBenchmarkRead } from "@/lib/api/types";
import { benchmarkText, hasComparablePrice, type BenchmarkTone } from "@/lib/listings/benchmark";

/**
 * «Ця ціна проти типової» — рядком під ціною оголошення.
 *
 * ## Чому саме тут і ніде більше
 *
 * Це єдине місце, де людина дивиться на **одне** оголошення й має контекст,
 * щоб прийняти твердження про ринок. У картці стрічки цього блока немає й не
 * буде: бенчмарк — запит на кожне оголошення окремо, а стрічка довантажується
 * порціями, тож значок у картці означав би N запитів на сторінку списку.
 *
 * ## 🔴 Чому дві межі, а не смужка з позначкою «медіана»
 *
 * Медіана відома **з точністю до кошика** `[median_low, median_high)` —
 * так її й віддає контракт (`apps/api/app/schemas/price_benchmark.py`). Одна
 * позначка на шкалі або одне число «≈ 27 000» були б твердженням про
 * точність, якої в даних немає. Тому шкала тут — **смуга-кошик**:
 * зафарбований проміжок від нижньої межі до верхньої і позначка ціни самого
 * оголошення відносно нього. Ніде — ні в тексті, ні в геометрії — не
 * рахується `(low + high) / 2`.
 *
 * ## 🔴 Чому блок не зникає при `unknown`
 *
 * Мовчазне зникнення читалося б як «з ціною все гаразд». `unknown` — названа
 * відповідь («замало оголошень у цій категорії»), і сказати її треба вголос,
 * без чисел, без нуля й без прочерку. Увесь текст збирається в
 * `lib/listings/benchmark.ts`, щоб бути під юніт-тестом; тут — розкладка.
 */

interface ToneStyle {
  /** Значок вердикту — трендові стрілки лише там, де тренд справді є. */
  Icon: typeof ScaleIcon;
  /** Колір заголовка. Тон спокійний: це довідка, а не помилка. */
  headline: string;
  /** Заливка зафарбованого проміжку на смузі. */
  bar: string;
}

/**
 * `Record<BenchmarkTone, …>` навмисно: новий тон має ламати збірку тут, а не
 * мовчки провалюватися в `default` і малюватися чужим кольором.
 */
const TONE_STYLES: Record<BenchmarkTone, ToneStyle> = {
  below: {
    Icon: TrendingDownIcon,
    headline: "text-emerald-600 dark:text-emerald-400",
    bar: "bg-emerald-500/25",
  },
  within: { Icon: ScaleIcon, headline: "text-foreground", bar: "bg-primary/20" },
  above: {
    Icon: TrendingUpIcon,
    headline: "text-amber-600 dark:text-amber-400",
    bar: "bg-amber-500/25",
  },
  unknown: { Icon: HelpCircleIcon, headline: "text-muted-foreground", bar: "bg-muted" },
};

export function PriceBenchmark({ benchmark }: { benchmark: PriceBenchmarkRead }) {
  const text = benchmarkText(benchmark);
  const { Icon, headline, bar } = TONE_STYLES[text.tone];
  // ⚠️ Договірна ціна: діапазон показати можна, вердикт — ні, порівнювати
  // нема чого. Тоді заголовок мовчить про «дешевше/дорожче».
  const comparable = hasComparablePrice(benchmark);
  const title =
    text.tone === "unknown" || comparable ? text.headline : "Типова ціна в цьому сегменті";

  return (
    <section
      aria-label="Ця ціна проти типової"
      className="rounded-xl border px-4 py-3 text-sm"
      data-testid="price-benchmark"
      data-verdict={benchmark.verdict}
    >
      <p className={`flex items-center gap-2 font-medium ${headline}`}>
        <Icon aria-hidden className="size-4 shrink-0" />
        {title}
      </p>

      {text.range === null ? (
        <p className="text-muted-foreground mt-1.5 leading-relaxed">
          У цій категорії поки замало оголошень у цій валюті, щоб сказати, яка ціна тут типова.
        </p>
      ) : (
        <>
          {/*
            Смуга-кошик: увесь проміжок `median_low…median_high` зафарбований
            однаково. Позначки посередині немає навмисно — див. докстрінг.
          */}
          <div aria-hidden className="bg-muted/60 mt-2 h-1.5 overflow-hidden rounded-full">
            <div className={`h-full ${bar} ${barPosition(benchmark, comparable)}`} />
          </div>
          <p className="mt-2 leading-relaxed">{text.range}</p>
          {text.basis === null ? null : (
            <p className="text-muted-foreground mt-1 text-xs">{text.basis}</p>
          )}
        </>
      )}
    </section>
  );
}

/**
 * Де на смузі стоїть зафарбований кошик відносно ціни оголошення.
 *
 * Це не шкала з числами й не спроба відкласти ціну пропорційно — це три
 * положення, що показують те саме, що й вердикт: кошик правіше за ціну
 * (`below`), навколо неї (`within`), лівіше (`above`). Пропорція тут була б
 * вигадкою: меж усієї шкали сервіс не віддає, тільки один кошик.
 */
function barPosition(benchmark: PriceBenchmarkRead, comparable: boolean): string {
  if (!comparable) {
    return "ml-[25%] w-1/2";
  }
  switch (benchmark.verdict) {
    case "below":
      return "ml-[45%] w-[55%]";
    case "above":
      return "w-[55%]";
    default:
      return "ml-[22.5%] w-[55%]";
  }
}
