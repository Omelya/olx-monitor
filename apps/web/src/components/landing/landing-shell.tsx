import { RadarIcon } from "lucide-react";
import Link from "next/link";

import { ThemeToggle } from "@/components/theme-toggle";
import { ButtonLink } from "@/components/button-link";
import { LANDING_ROUTE, LOGIN_ROUTE, REGISTER_ROUTE } from "@/lib/routes";

/** Назва сервісу. Один рядок на весь лендінг — щоб не розійшлася по файлах. */
export const BRAND = "Знайдо";

/**
 * Каркас лендінгу: шапка, вміст, підвал.
 *
 * Власний, а не спільний із рештою, — рівно з тієї ж причини, що й у
 * `plans/layout.tsx`: `(app)` під воротарем, `(public)` — вузька шухляда під
 * листи, `(auth)` — картка входу. Лендінгу ж потрібна повна ширина й власна
 * шапка, у якій замість розділів застосунку стоять «Увійти» й
 * «Зареєструватися»: гість, що прийшов подивитися на сервіс, ходити по
 * розділах ще не може.
 *
 * ⚠️ Стару назву сервісу тут не вживаємо взагалі — лендінг уже «Знайдо».
 * Решта застосунку (шапка, `layout.tsx`, маніфест, листи) перейменовується
 * окремою задачею, тому розбіжність між цією сторінкою й кабінетом зараз
 * очікувана, а не забута.
 */
export function LandingShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
        <div className="mx-auto flex h-14 max-w-5xl items-center gap-2 px-4">
          <Link
            href={LANDING_ROUTE}
            className="focus-visible:ring-ring mr-auto flex items-center gap-2 rounded-md font-semibold tracking-tight whitespace-nowrap focus-visible:ring-3 focus-visible:outline-none"
          >
            <RadarIcon aria-hidden className="text-primary size-5" />
            {BRAND}
          </Link>
          <ThemeToggle />
          {/* На телефоні лишається тільки «Зареєструватися»: два сусідні
              заклики в шапці шириною 360 px просто переносяться рядком. */}
          <ButtonLink
            href={LOGIN_ROUTE}
            variant="ghost"
            size="sm"
            className="hidden sm:inline-flex"
          >
            Увійти
          </ButtonLink>
          <ButtonLink href={REGISTER_ROUTE} size="sm">
            Зареєструватися
          </ButtonLink>
        </div>
      </header>

      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-12 sm:py-16">{children}</main>

      <footer className="border-t">
        <div className="text-muted-foreground mx-auto flex max-w-5xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-6 text-sm">
          <span className="flex items-center gap-2 font-medium">
            <RadarIcon aria-hidden className="text-primary size-4" />
            {BRAND}
          </span>
          <span>Моніторинг оголошень OLX</span>
        </div>
      </footer>
    </div>
  );
}
