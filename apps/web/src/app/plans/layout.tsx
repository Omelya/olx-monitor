import { RadarIcon } from "lucide-react";
import Link from "next/link";

import { ThemeToggle } from "@/components/theme-toggle";
import { BRAND } from "@/lib/brand";
import { FILTERS_ROUTE } from "@/lib/routes";

/**
 * Каркас сторінки тарифів — власний, а не спільний із рештою.
 *
 * Ця сторінка не належить жодній із трьох наявних груп, і це не недогляд:
 *
 * • `(app)` дає шапку з розділами, але вона під middleware — тобто гість
 *   поїхав би на `/login`, а прайс має бути видно **до** реєстрації (рівно
 *   тому `GET /plans` у бекенді й публічний);
 * • `(public)` — шухляда шириною `max-w-sm` під сторінки з листів: у неї
 *   поміщається панель із кодом, а не дві полиці поруч;
 * • `(auth)` — форма входу.
 *
 * Тому тут мінімум: логотип, тема — і жодної навігації по розділах. Гість, що
 * прийшов подивитися на тарифи, ще не має куди по ній ходити, а залогінений
 * приходить сюди з налаштувань і повертається кнопкою «назад». Ні постійного
 * sidebar, ні гамбургера тут немає саме тому: вони ведуть у застосунок, куди
 * гостя все одно не пустять.
 *
 * Рядок шапки тягнеться до `max-w-7xl` — щоб логотип стояв там само, звідки
 * людина сюди прийшла, а не стрибав праворуч на вужчій стелі. Контент при
 * цьому лишається в `max-w-3xl`: сітка тарифів — це текст, а не таблиця.
 *
 * Логотип веде на `/filters`: гостя звідти middleware приведе на вхід, а
 * залогіненого — у застосунок. Це рівно те, чого хоче кожен із них.
 */
export default function PlansLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="bg-background/80 sticky top-0 z-40 border-b backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-2 px-4">
          <Link
            href={FILTERS_ROUTE}
            className="focus-visible:ring-ring mr-auto flex items-center gap-2 rounded-md font-semibold tracking-tight whitespace-nowrap focus-visible:ring-3 focus-visible:outline-none"
          >
            <RadarIcon aria-hidden className="text-primary size-5" />
            {BRAND}
          </Link>
          <ThemeToggle />
        </div>
      </header>
      <main className="mx-auto w-full max-w-3xl flex-1 px-4 py-6 pb-16">{children}</main>
    </div>
  );
}
