import { RadarIcon } from "lucide-react";
import Link from "next/link";

import { HeaderNav } from "@/components/header-nav";
import { LogoutButton } from "@/components/logout-button";
import { ThemeToggle } from "@/components/theme-toggle";
import { FILTERS_ROUTE } from "@/lib/routes";

/**
 * Шапка застосунку: логотип-посилання на список фільтрів, розділи, тема, вихід.
 *
 * `whitespace-nowrap` на логотипі — не косметика: без нього «OLX Monitor»
 * розривається на два рядки й розпирає шапку по висоті, щойно решті елементів
 * стає тісно. Видно це стає на межі, де вже показані підписи розділів
 * (`md`, див. `header-nav.tsx`), а місця обмаль — тоді flex воліє зламати
 * текст, а не звузити сусідів.
 */
export function SiteHeader({ email }: { email?: string }) {
  return (
    <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
      <div className="mx-auto flex h-14 max-w-3xl items-center gap-2 px-4">
        <Link
          href={FILTERS_ROUTE}
          className="focus-visible:ring-ring mr-auto flex items-center gap-2 rounded-md font-semibold tracking-tight whitespace-nowrap focus-visible:ring-3 focus-visible:outline-none"
        >
          <RadarIcon aria-hidden className="text-primary size-5" />
          OLX Monitor
        </Link>
        {email ? (
          <span className="text-muted-foreground max-w-40 truncate text-sm max-md:hidden">
            {email}
          </span>
        ) : null}
        <HeaderNav />
        <ThemeToggle />
        <LogoutButton />
      </div>
    </header>
  );
}
