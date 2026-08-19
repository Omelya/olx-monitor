"use client";

import { BellIcon, HistoryIcon, ListFilterIcon, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { CHANNELS_ROUTE, FILTERS_ROUTE, HISTORY_ROUTE } from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Розділи застосунку в шапці. Клієнтський компонент рівно заради `usePathname`:
 * без підсвіченого поточного розділу з трьох однакових іконок незрозуміло, де
 * ти зараз.
 *
 * Підписи ховаються на вузьких екранах, іконки лишаються завжди — на телефоні
 * поруч із темою і виходом три слова просто не вміщаються. Пошта до цієї
 * тісноти не додається: її `max-md:hidden` (`site-header.tsx`) спрацьовує
 * раніше за `max-sm`, тож на 360px у шапці лишаються логотип, три іконки й
 * дві кнопки — це вміщається із запасом.
 */
const SECTIONS: { href: string; label: string; icon: LucideIcon }[] = [
  { href: FILTERS_ROUTE, label: "Фільтри", icon: ListFilterIcon },
  { href: HISTORY_ROUTE, label: "Історія", icon: HistoryIcon },
  { href: CHANNELS_ROUTE, label: "Сповіщення", icon: BellIcon },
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
            <span className="max-sm:sr-only">{label}</span>
          </Link>
        );
      })}
    </nav>
  );
}
