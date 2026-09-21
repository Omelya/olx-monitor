import { RadarIcon } from "lucide-react";

import { ThemeToggle } from "@/components/theme-toggle";
import { BRAND } from "@/lib/brand";

/**
 * Обгортка сторінок за посиланнями з листів (`/email/confirm`,
 * `/email/unsubscribe`).
 *
 * Навігації тут немає навмисно: сюди приходять із поштового клієнта, часто без
 * сесії, і меню «Фільтри / Історія» веде б людину на сторінку входу замість
 * того, заради чого вона натиснула посилання.
 */
export default function PublicLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col">
      <div className="flex justify-end p-3">
        <ThemeToggle />
      </div>
      <main className="flex flex-1 items-start justify-center px-4 pt-4 pb-16 sm:items-center sm:pt-0 sm:pb-24">
        <div className="w-full max-w-sm space-y-8">
          <div className="flex flex-col items-center gap-2 text-center">
            <RadarIcon aria-hidden className="text-primary size-8" />
            <h1 className="font-heading text-2xl font-semibold tracking-tight">{BRAND}</h1>
          </div>
          {children}
        </div>
      </main>
    </div>
  );
}
