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
 * Розділи застосунку в шапці. Клієнтський компонент рівно заради `usePathname`:
 * без підсвіченого поточного розділу з трьох однакових іконок незрозуміло, де
 * ти зараз.
 *
 * Підписи ховаються на вузьких екранах, іконки лишаються завжди — на телефоні
 * поруч із темою і виходом п'ять слів просто не вміщаються.
 *
 * ⚠️ Межа показу підписів — `lg` (1024px). Ось звідки вона, у заміряних
 * числах (Chromium, шрифт застосунку, пошта e2e довжиною ~45 символів).
 *
 * Рядок шапки — 736px: `max-w-3xl` (768) мінус `px-4` (32). Постійні
 * мешканці рядка: логотип 121px, тема 32px, вихід 74px і чотири проміжки
 * `gap-2` = 32px, разом **259px**. На навігацію з поштою лишається **477px**.
 *
 * Навігація сама коштує:
 *   • самими іконками — **168px**;
 *   • з підписами — **556px** (Фільтри 97 + Стеження 106 + Історія 85 +
 *     Сповіщення 120 + Налаштування 140, плюс проміжки).
 *
 * Звідси весь розклад:
 *   • до `md` — іконки (168px), пошта схована: 121+168+32+74+32 = 427px;
 *   • `md`…`lg` — іконки плюс пошта (160px): 587px у 736px, з запасом;
 *   • від `lg` — підписи (556px), пошта схована: 815px… і ось тут увага.
 *
 * ⚠️⚠️ **815px у 736px — рядок переповнений навіть без пошти.** Підписи й
 * пошта разом не вміщаються ні за яких налаштувань flex: 556 > 477 ще до
 * того, як пошта попросить перший піксель. Саме тому пошта має `lg:hidden`
 * (`site-header.tsx`), а не «хай стискається»: доти вона й стискалася — рівно
 * до нуля, і це був не тест, а справжня поломка (див. там-таки докстрінг).
 *
 * Залишкові 79px переповнення при підписах з'їдає `mr-auto` на логотипі:
 * навігація тисне його вліво до 121px власної ширини, далі стискати нікого,
 * і рядок сходиться. Запас тут **від'ємний** — шостий розділ (~+110px) уже
 * нікуди не покласти, і його доведеться або ховати в «ще», або різати підписи
 * до `xl`. Це не «колись потім», це наступний доданий пункт.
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

/**
 * Пункт адмінки — окремо від `SECTIONS` і **завжди самою іконкою**.
 *
 * Причина в арифметиці вище: при показаних підписах рядок шапки вже
 * переповнений на 79px, і шостий підпис (~+110px) не покласти нікуди. Тому
 * підпису тут немає ні на якій ширині — лишається `sr-only` для скрінрідера й
 * `title` для миші. Це той самий компроміс, що описаний вище як «наступний
 * доданий пункт доведеться ховати», тільки прийнятий свідомо: адмінка — розділ
 * для кількох людей у сервісі, і платити за неї підписами п'яти розділів, які
 * потрібні всім, було б неправильним обміном.
 *
 * Стоїть **останнім**, за налаштуваннями: це не щоденний розділ, а службовий.
 */
export function HeaderNav({ admin = false }: { admin?: boolean }) {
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
      {admin ? (
        <Link
          href={ADMIN_ROUTE}
          title="Адмінка"
          aria-current={pathname.startsWith(ADMIN_ROUTE) ? "page" : undefined}
          className={cn(
            "focus-visible:ring-ring inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-sm focus-visible:ring-3 focus-visible:outline-none",
            pathname.startsWith(ADMIN_ROUTE)
              ? "bg-muted text-foreground font-medium"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <ShieldIcon aria-hidden className="size-4 shrink-0" />
          <span className="sr-only">Адмінка</span>
        </Link>
      ) : null}
    </nav>
  );
}
