"use client";

import {
  ClipboardListIcon,
  GaugeIcon,
  RadioTowerIcon,
  ShieldAlertIcon,
  UsersIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  ADMIN_AUDIT_ROUTE,
  ADMIN_ROUTE,
  ADMIN_SOURCES_ROUTE,
  ADMIN_SUSPICIOUS_ROUTE,
  ADMIN_USERS_ROUTE,
} from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Розділи адмінки. Клієнтський компонент рівно заради `usePathname` — з тієї
 * ж причини, що й `section-nav.tsx`: без підсвіченого поточного розділу
 * незрозуміло, де ти зараз.
 *
 * Окрема смуга над вмістом, а не пункти в загальній навігації сервісу: це два
 * різні рівні. Sidebar (`app-sidebar.tsx`) веде **по сервісу** й має серед
 * розділів «Адмінку» одним пунктом; ця смуга веде **всередині** адмінки, куди
 * той пункт привів. Злити їх означало б підмішати п'ять службових розділів,
 * видимих кільком людям, до списку, яким щодня ходять усі.
 *
 * ⚠️ **Дашборд підсвічується лише на точному збігу.** Решта розділів лежать
 * під `/admin/…`, тобто префіксна перевірка, яка годиться для них, зробила б
 * `/admin` активним завжди — на кожній сторінці адмінки горіли б два пункти.
 */
const SECTIONS: { href: string; label: string; icon: typeof GaugeIcon; exact?: boolean }[] = [
  { href: ADMIN_ROUTE, label: "Навантаження", icon: GaugeIcon, exact: true },
  { href: ADMIN_USERS_ROUTE, label: "Користувачі", icon: UsersIcon },
  { href: ADMIN_SUSPICIOUS_ROUTE, label: "Підозрілі", icon: ShieldAlertIcon },
  { href: ADMIN_AUDIT_ROUTE, label: "Журнал дій", icon: ClipboardListIcon },
  { href: ADMIN_SOURCES_ROUTE, label: "Джерела", icon: RadioTowerIcon },
];

export function AdminNav() {
  const pathname = usePathname();

  return (
    <nav aria-label="Розділи адміністрування" className="mb-6 flex flex-wrap items-center gap-1">
      {SECTIONS.map(({ href, label, icon: Icon, exact }) => {
        const current = exact
          ? pathname === href
          : pathname === href || pathname.startsWith(`${href}/`);
        return (
          <Link
            key={href}
            href={href}
            aria-current={current ? "page" : undefined}
            className={cn(
              "focus-visible:ring-ring inline-flex h-9 items-center gap-2 rounded-lg px-3 text-sm focus-visible:ring-3 focus-visible:outline-none",
              current
                ? "bg-muted text-foreground font-medium"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
