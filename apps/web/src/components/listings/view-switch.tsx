"use client";

import { LayoutGridIcon, ListIcon } from "lucide-react";

import { cn } from "@/lib/utils";
import { LIST_VIEWS, type ListView } from "@/lib/listings/view";
import { useListView } from "@/lib/listings/view-context";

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
 * **Перемальовується одразу, зберігається потім.** І перемикач, і сама стрічка
 * читають той самий вигляд із `ListViewProvider`
 * (`lib/listings/view-context.tsx`), тож новий вигляд видно в тому ж кадрі, що
 * й клік, а серверна дія їде слідом; поки вона в дорозі, кнопки не блокуються.
 * Чекати на відповідь тут не можна: людина перемикає вигляд, щоб побачити
 * список іншим, і затримка в пів секунди на кожен клік перетворила б це на
 * найповільнішу дію в застосунку.
 *
 * ⚠️ Свого стану компонент **не тримає навмисно**. Коли вигляд жив тут у
 * `useOptimistic`, а стрічка малювалася з серверного пропса, швидкі
 * перемикання розсинхронізовували їх: оптимістичне значення React скидав по
 * завершенні переходу, а новий пропс ще не приїхав із ревалідації. Одне
 * джерело правди в контексті прибирає цю гонку як клас.
 *
 * Це `radiogroup`, а не дві кнопки: варіанти взаємовиключні, і саме так
 * скрінрідер прочитає «обрано 1 з 2», а стрілки перемкнуть вигляд з клавіатури.
 */
export function ViewSwitch() {
  const { view, select } = useListView();

  return (
    <div
      role="radiogroup"
      aria-label="Вигляд списку"
      className="bg-muted/60 inline-flex items-center gap-0.5 rounded-lg p-0.5"
    >
      {LIST_VIEWS.map((value) => {
        const Icon = VIEW_ICONS[value];
        const isActive = value === view;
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
