"use client";

import { LayoutGridIcon, ListIcon } from "lucide-react";
import { useOptimistic, useTransition } from "react";

import { cn } from "@/lib/utils";
import { LIST_VIEWS, type ListView } from "@/lib/listings/view";
import { saveListViewAction } from "@/lib/listings/view-actions";

const VIEW_LABELS: Record<ListView, string> = {
  list: "Списком",
  grid: "Плиткою",
};

const VIEW_ICONS: Record<ListView, typeof ListIcon> = {
  list: ListIcon,
  grid: LayoutGridIcon,
};

/**
 * Перемикач вигляду списку оголошень.
 *
 * Вибір зберігається в профіль (`PATCH /me/preferences`), а не в
 * `localStorage`: обіцянка звучить як «обрав плитку — завжди бачиш плитку», а
 * `localStorage` живе рівно в одному браузері.
 *
 * **Перемальовується одразу, зберігається потім.** `useOptimistic` показує
 * новий вигляд у тому ж кадрі, що й клік, а серверна дія їде слідом; поки вона
 * в дорозі, кнопки не блокуються. Чекати на відповідь тут не можна: людина
 * перемикає вигляд, щоб побачити список іншим, і затримка в пів секунди на
 * кожен клік перетворила б це на найповільнішу дію в застосунку.
 *
 * Якщо запис не вдався, React сам відкотить оптимістичне значення до того, що
 * прийшло пропсом, — тобто перемикач повернеться в стан, який справді
 * збережений. Окремого повідомлення про помилку тут немає навмисно: вигляд
 * списку не варт того, щоб перебивати людині роботу тостом.
 *
 * Це `radiogroup`, а не дві кнопки: варіанти взаємовиключні, і саме так
 * скрінрідер прочитає «обрано 1 з 2», а стрілки перемкнуть вигляд з клавіатури.
 */
export function ViewSwitch({ view }: { view: ListView }) {
  const [optimisticView, setOptimisticView] = useOptimistic(view);
  const [, startTransition] = useTransition();

  const select = (next: ListView) => {
    if (next === optimisticView) {
      return;
    }
    // `useOptimistic` дозволено чіпати лише всередині переходу — інакше React
    // не має до чого прив'язати відкат.
    startTransition(async () => {
      setOptimisticView(next);
      await saveListViewAction(next);
    });
  };

  return (
    <div
      role="radiogroup"
      aria-label="Вигляд списку"
      className="bg-muted/60 inline-flex items-center gap-0.5 rounded-lg p-0.5"
    >
      {LIST_VIEWS.map((value) => {
        const Icon = VIEW_ICONS[value];
        const isActive = value === optimisticView;
        return (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={isActive}
            onClick={() => select(value)}
            className={cn(
              "focus-visible:ring-ring inline-flex cursor-pointer items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:ring-3 focus-visible:outline-none",
              isActive
                ? "bg-background text-foreground shadow-sm"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon aria-hidden className="size-4" />
            {VIEW_LABELS[value]}
          </button>
        );
      })}
    </div>
  );
}
