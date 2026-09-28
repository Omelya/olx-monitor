import { RadarIcon } from "lucide-react";
import Link from "next/link";

import { LogoutButton } from "@/components/logout-button";
import { NavDrawer } from "@/components/nav-drawer";
import { ThemeToggle } from "@/components/theme-toggle";
import type { UserRole } from "@/lib/api/types";
import { isModerator } from "@/lib/auth/roles";
import { BRAND } from "@/lib/brand";
import { FILTERS_ROUTE } from "@/lib/routes";

/**
 * Шапка застосунку: гамбургер (до `lg`), логотип, пошта, тема, вихід.
 *
 * 🔴 **Розділів у рядку шапки більше немає.** Вони переїхали в постійний лівий
 * sidebar на ПК (`app-sidebar.tsx`) і в висувну панель на телефоні
 * (`nav-drawer.tsx`). Причина переїзду — в рядок вони не вміщалися: при
 * показаних підписах навігація просила більше ширини, ніж у рядку лишалося
 * вільної, тож підписи доводилося ховати на вузьких екранах, «Адмінка» жила
 * зовсім без підпису, а шостий розділ не було куди покласти. У вертикальній
 * колонці цього дефіциту немає, і кожен розділ має повний підпис на будь-якій
 * ширині.
 *
 * Тому тепер рядок шапки **просторий**: у ньому живуть лише логотип, пошта й
 * дві кнопки. Жодної боротьби за пікселі тут більше не ведеться, і числових
 * заміряних розкладів, які доводилося тримати в цьому докстрінгу, теж не
 * лишилося — вони описували зниклу проблему.
 *
 * Стеля рядка — `max-w-7xl`, **та сама, що в каркаса під ним** (`(app)` і
 * `(admin)` layout). Це не декоративний збіг: логотип має стояти рівно над
 * sidebar, а тема з виходом — над правим краєм контенту. Ширша за каркас
 * шапка роз'їжджалася б із ним на великому моніторі, і вертикаль лівого краю
 * ламалася б саме там, де її найкраще видно.
 *
 * ⚠️ **Пошта показується від `md` (768px) і вище** — уже без `lg:hidden`.
 * Раніше вона ховалася від 1024px не тому, що там зайва, а тому, що підписи
 * розділів забирали рядок і flex вичавлював її рівно до нуля: елемент був у
 * DOM, а користувач своєї адреси не бачив. Разом із навігацією зникла й
 * причина ховати — тепер адреса видна скрізь, де для неї є місце. До `md`
 * її, як і раніше, немає: там у рядку стоїть гамбургер, а повне значення
 * завжди є на `/settings` у картці «Обліковий запис».
 *
 * `whitespace-nowrap` на логотипі лишається як сторожа. Для «Знайдо» це одне
 * слово, яке перенести нема де, тож зараз клас нічого не робить — але назва
 * живе в `lib/brand.ts` і одного дня може стати двослівною. Саме так було з
 * попередньою назвою: без цього класу вона розривалася на два рядки й
 * розпирала шапку по висоті, щойно решті елементів ставало тісно.
 *
 * 🔴 **`role` вирішує лише те, чи показувати пункт «Адмінка».** Звичайний
 * користувач не має бачити навіть натяку на її існування — інакше посилання
 * саме по собі стає повідомленням «адмінка є, спробуй зайти». Це та сама
 * картина, яку тримає `notFound()` у `(admin)/layout.tsx`: для того, хто не
 * адмін, адмінки в сервісі немає ніде — ні в sidebar, ні в drawer, ні за
 * адресою.
 *
 * ⚠️ Прапорець тут — **підказка інтерфейсу, а не дозвіл**: доступ стереже
 * серверний layout, і сховане посилання нічого не захищає само по собі. Воно
 * лише прибирає з очей те, чого людині все одно не відкриють.
 */
export function SiteHeader({ email, role }: { email?: string; role?: UserRole }) {
  return (
    <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
      <div className="mx-auto flex h-14 w-full max-w-7xl items-center gap-2 px-4">
        <NavDrawer admin={isModerator(role)} />
        <Link
          href={FILTERS_ROUTE}
          className="focus-visible:ring-ring mr-auto flex items-center gap-2 rounded-md font-semibold tracking-tight whitespace-nowrap focus-visible:ring-3 focus-visible:outline-none"
        >
          <RadarIcon aria-hidden className="text-primary size-5" />
          {BRAND}
        </Link>
        {email ? (
          <span
            title={email}
            className="text-muted-foreground max-w-60 shrink-0 truncate text-sm max-md:hidden"
          >
            {email}
          </span>
        ) : null}
        <ThemeToggle />
        <LogoutButton />
      </div>
    </header>
  );
}
