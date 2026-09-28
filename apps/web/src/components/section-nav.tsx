"use client";

import {
  BellIcon,
  EyeIcon,
  HistoryIcon,
  ListFilterIcon,
  SettingsIcon,
  ShieldIcon,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  ADMIN_ROUTE,
  CHANNELS_ROUTE,
  FILTERS_ROUTE,
  HISTORY_ROUTE,
  SETTINGS_ROUTE,
  WATCHES_ROUTE,
} from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Розділи застосунку — вертикальним списком із повними підписами.
 *
 * Навігація більше не живе в рядку шапки, і це головна зміна: у шапці запас
 * ширини був **від'ємний** (підписи просили 556px там, де вільних лишалося
 * 477), через що підписи ховалися на вузьких екранах, пошта витискалася в нуль,
 * а «Адмінка» взагалі лишилася без підпису. Вертикальна колонка знімає всю ту
 * арифметику разом: ширина пункту в ній — це ширина панелі, а не решта рядка,
 * тож підпис отримує кожен розділ і на кожній ширині.
 *
 * Клієнтський компонент рівно заради `usePathname`: без підсвіченого поточного
 * розділу з однакових іконок незрозуміло, де ти зараз.
 *
 * 🔴 **Один компонент на два місця — ПК-sidebar і мобільний drawer.** Списку
 * розділів існує рівно один, і розходитися їм нема з чого: різниця між
 * панелями суто в тому, хто їх показує й коли. Дві копії розмітки означали б,
 * що доданий розділ треба не забути вписати двічі, — а забути можна.
 *
 * ⚠️ **`aria-label` приходить ззовні, і це не косметика.** Sidebar і drawer
 * ніколи не бувають у DOM одночасно (drawer зовсім не змонтований, доки
 * закритий, — `keepMounted` у Base UI за замовчуванням `false`), але на
 * мобільному у відкритому drawer поруч із ним стоїть прихований `lg`-sidebar.
 * Однаковий `aria-label` на обох зробив би `getByRole("navigation", { name:
 * "Розділи" })` неоднозначним і поклав би e2e в strict-mode violation. Тому
 * назви різні, а не однакові «як зручніше».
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

/**
 * Пункт адмінки — окремо від `SECTIONS`, **із нормальним підписом** і завжди
 * останнім.
 *
 * Підпис з'явився саме завдяки цій задачі. Раніше його не було ні на якій
 * ширині (лишалися `sr-only` та `title`), і причина була суто арифметична:
 * шостий підпис у переповненому рядку шапки не було куди покласти. У колонці
 * місця вдосталь, тож компроміс скасовано — розділ підписаний так само, як
 * решта.
 *
 * Останнім, за налаштуваннями: це не щоденний розділ, а службовий.
 *
 * 🔴 Показувати його вирішує `role` (`isModerator`), і рішення приймається в
 * `site-header.tsx` — тут лише прапорець. Звичайний користувач не має бачити
 * пункт **ні в sidebar, ні в drawer**: саме посилання є повідомленням «адмінка
 * існує». Це підказка інтерфейсу, а не дозвіл — доступ стереже
 * `(admin)/layout.tsx`.
 */
export function SectionNav({
  admin = false,
  label,
  onNavigate,
}: {
  admin?: boolean;
  /** Доступна назва панелі. Мусить бути різною в sidebar і drawer — див. докстрінг вище. */
  label: string;
  /** Викликається після кліку по розділу: drawer закриває себе, sidebar не передає нічого. */
  onNavigate?: () => void;
}) {
  const pathname = usePathname();

  const items = [
    ...SECTIONS,
    ...(admin ? [{ href: ADMIN_ROUTE, label: "Адмінка", icon: ShieldIcon }] : []),
  ];

  return (
    <nav aria-label={label} className="flex flex-col gap-0.5">
      {items.map(({ href, label: itemLabel, icon: Icon }) => {
        const current = pathname === href || pathname.startsWith(`${href}/`);
        return (
          <Link
            key={href}
            href={href}
            onClick={onNavigate}
            aria-current={current ? "page" : undefined}
            className={cn(
              "focus-visible:ring-ring inline-flex h-9 items-center gap-2 rounded-lg px-3 text-sm focus-visible:ring-3 focus-visible:outline-none",
              current
                ? "bg-muted text-foreground font-medium"
                : "text-muted-foreground hover:text-foreground hover:bg-muted/50",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            {itemLabel}
          </Link>
        );
      })}
    </nav>
  );
}
