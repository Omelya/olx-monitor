import { BellIcon, RadarIcon } from "lucide-react";
import Link from "next/link";

import { LogoutButton } from "@/components/logout-button";
import { ThemeToggle } from "@/components/theme-toggle";
import { CHANNELS_ROUTE, FILTERS_ROUTE } from "@/lib/routes";

/** Шапка застосунку: логотип-посилання на список фільтрів, тема, вихід. */
export function SiteHeader({ email }: { email?: string }) {
  return (
    <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
      <div className="mx-auto flex h-14 max-w-3xl items-center gap-2 px-4">
        <Link
          href={FILTERS_ROUTE}
          className="focus-visible:ring-ring mr-auto flex items-center gap-2 rounded-md font-semibold tracking-tight focus-visible:ring-3 focus-visible:outline-none"
        >
          <RadarIcon aria-hidden className="text-primary size-5" />
          OLX Monitor
        </Link>
        {email ? (
          <span className="text-muted-foreground max-w-40 truncate text-sm max-sm:hidden">
            {email}
          </span>
        ) : null}
        <Link
          href={CHANNELS_ROUTE}
          aria-label="Сповіщення"
          title="Сповіщення"
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex size-8 items-center justify-center rounded-lg focus-visible:ring-3 focus-visible:outline-none"
        >
          <BellIcon aria-hidden className="size-4" />
        </Link>
        <ThemeToggle />
        <LogoutButton />
      </div>
    </header>
  );
}
