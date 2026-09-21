import { RadarIcon } from "lucide-react";
import Link from "next/link";

import { HeaderNav } from "@/components/header-nav";
import { LogoutButton } from "@/components/logout-button";
import { ThemeToggle } from "@/components/theme-toggle";
import type { UserRole } from "@/lib/api/types";
import { isModerator } from "@/lib/auth/roles";
import { BRAND } from "@/lib/brand";
import { FILTERS_ROUTE } from "@/lib/routes";

/**
 * Шапка застосунку: логотип-посилання на список фільтрів, розділи, тема, вихід.
 *
 * `whitespace-nowrap` на логотипі лишається як сторожа. Для «Знайдо» це
 * одне слово, яке перенести нема де, тож зараз клас нічого не робить —
 * але назва живе в `lib/brand.ts` і одного дня може стати двослівною. Саме
 * так було з попередньою назвою: без цього класу вона розривалася на два
 * рядки й розпирала шапку по висоті, щойно решті елементів ставало тісно.
 *
 * ⚠️ Пошта живе рівно в смузі `md`…`lg` (768–1023px) — і це не примха, а
 * єдина смуга, де вона поміщається. Рядок шапки має 736px (`max-w-3xl` мінус
 * `px-4`), і при показаних підписах розділів на нього вже претендують
 * 781px: логотип 87 + навігація 556 + тема 32 + вихід 74 + чотири проміжки 32.
 * Пошта в такому рядку — єдиний, хто вміє стискатися, тож flex вичавлював її
 * рівно до нуля: `max-w-40 truncate` обрізав би текст, якби елементу лишили
 * хоч якусь ширину, а йому не лишалося жодного пікселя. Тобто користувач із
 * будь-якою поштою не бачив її взагалі, а Playwright бачив `hidden`.
 *
 * Чому не «дати пошті `min-w-0` й нехай стискається чесно»: не сходиться
 * арифметика. Навіть при нульовій пошті навігація з підписами просить 556px
 * там, де вільних 511px. Підписи й пошта в 736px не вміщаються ні за яких
 * налаштувань flex — тому вони й рознесені по різних смугах:
 *   • `md` (768–1023px): навігація самими іконками (168px) → пошті лишається
 *     343px, вона займає свої 160px і читається;
 *   • `lg`+ (від 1024px): підписи розділів забирають рядок, пошта ховається —
 *     її повне значення завжди є на `/settings` у картці «Обліковий запис».
 *
 * Ховати саме пошту (а не підписи) — бо підписи потрібні щоразу, коли треба
 * кудись перейти, а власна адреса — одноразова довідка «під ким я зайшов».
 *
 * 🔴 **`role` вирішує лише те, чи показувати пункт «Адмінка».** Звичайний
 * користувач не має бачити навіть натяку на її існування — інакше посилання
 * саме по собі стає повідомленням «адмінка є, спробуй зайти». Це та сама
 * картина, яку тримає `notFound()` у `(admin)/layout.tsx`: для того, хто не
 * адмін, адмінки в сервісі немає ніде — ні в шапці, ні за адресою.
 *
 * ⚠️ Прапорець тут — **підказка інтерфейсу, а не дозвіл**: доступ стереже
 * серверний layout, і сховане посилання нічого не захищає само по собі. Воно
 * лише прибирає з очей те, чого людині все одно не відкриють.
 */
export function SiteHeader({ email, role }: { email?: string; role?: UserRole }) {
  return (
    <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
      <div className="mx-auto flex h-14 max-w-3xl items-center gap-2 px-4">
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
            className="text-muted-foreground max-w-40 shrink-0 truncate text-sm max-md:hidden lg:hidden"
          >
            {email}
          </span>
        ) : null}
        <HeaderNav admin={isModerator(role)} />
        <ThemeToggle />
        <LogoutButton />
      </div>
    </header>
  );
}
