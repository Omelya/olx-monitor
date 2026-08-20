"use client";

import {
  BellIcon,
  EyeIcon,
  HistoryIcon,
  ListFilterIcon,
  SettingsIcon,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  CHANNELS_ROUTE,
  FILTERS_ROUTE,
  HISTORY_ROUTE,
  SETTINGS_ROUTE,
  WATCHES_ROUTE,
} from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Розділи застосунку в шапці. Клієнтський компонент рівно заради `usePathname`:
 * без підсвіченого поточного розділу з трьох однакових іконок незрозуміло, де
 * ти зараз.
 *
 * Підписи ховаються на вузьких екранах, іконки лишаються завжди — на телефоні
 * поруч із темою і виходом чотири слова просто не вміщаються.
 *
 * ⚠️ Межа показу підписів — `md` (768px), а не `sm`. Це заміряно, а не вгадано,
 * і четвертий розділ («Налаштування») її зсунув: на `sm` (640px) підписи вже
 * було б видно, а пошту (`max-md:hidden` у `site-header.tsx`) ще ні — і при
 * чотирьох розділах контент важив 663px у контейнері 608px, тобто шапка
 * ламалася саме в смузі 640–767px. З показом від `md` підписи з'являються
 * рівно тоді, коли зникає пошта, і найщільніша точка (768px) сходиться
 * без запасу-в-мінус: 736px контенту в 736px контейнера.
 *
 * ⚠️⚠️ **П'ятий розділ («Стеження») цей запас вичерпав.** Той самий підрахунок
 * на 768px дає вже понад 800px контенту в контейнері 736px, тобто підписи від
 * `md` знову ламали б шапку — тепер у смузі 768–1023px. Тому межа показу
 * підписів піднята до `lg` (1024px): на `md` лишаються самі іконки, і це
 * дешевше за дві альтернативи — ховати розділ у «ще» (стеження й фільтри —
 * рівноправна пара, і ховати одне з них означало б збрехати про їхній
 * зв'язок) або різати іконки.
 *
 * Іконки при цьому не зменшувалися: `size-4` — це нижня межа, за якою вони
 * перестають читатися, а місце економиться саме на підписах.
 */
const SECTIONS: { href: string; label: string; icon: LucideIcon }[] = [
  { href: FILTERS_ROUTE, label: "Фільтри", icon: ListFilterIcon },
  // Стеження стоїть одразу за фільтрами навмисно: це сусідні способи стежити
  // за OLX (запит проти конкретного оголошення), і поруч вони читаються як
  // пара, а не як розділ, загублений між історією й налаштуваннями.
  { href: WATCHES_ROUTE, label: "Стеження", icon: EyeIcon },
  { href: HISTORY_ROUTE, label: "Історія", icon: HistoryIcon },
  { href: CHANNELS_ROUTE, label: "Сповіщення", icon: BellIcon },
  { href: SETTINGS_ROUTE, label: "Налаштування", icon: SettingsIcon },
];

export function HeaderNav() {
  const pathname = usePathname();

  return (
    <nav aria-label="Розділи" className="flex items-center gap-0.5">
      {SECTIONS.map(({ href, label, icon: Icon }) => {
        const current = pathname === href || pathname.startsWith(`${href}/`);
        return (
          <Link
            key={href}
            href={href}
            title={label}
            aria-current={current ? "page" : undefined}
            className={cn(
              "focus-visible:ring-ring inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-sm focus-visible:ring-3 focus-visible:outline-none",
              current
                ? "bg-muted text-foreground font-medium"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            <span className="max-lg:sr-only">{label}</span>
          </Link>
        );
      })}
    </nav>
  );
}
