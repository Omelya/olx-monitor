import { SectionNav } from "@/components/section-nav";

/**
 * Постійний лівий sidebar — навігація по розділах на ПК.
 *
 * Показується від `lg` (1024px) і вище, нижче зникає зовсім: на телефоні ті
 * самі розділи живуть у drawer (`nav-drawer.tsx`), який відкриває гамбургер у
 * шапці. Межа саме `lg`, а не `md`, бо sidebar забирає 256px (`w-64`) — у
 * 768px після нього лишилося б менше за читабельну колонку тексту.
 *
 * `sticky top-14` і `h-[calc(100dvh-3.5rem)]`: шапка має висоту `h-14`
 * (56px = 3.5rem) і теж липка, тож sidebar починається рівно під нею й займає
 * решту висоти екрана. Власна прокрутка (`overflow-y-auto`) — на випадок, коли
 * розділів стане більше, ніж поміщається у низький монітор; сторінка при цьому
 * прокручується окремо, і список розділів із неї не їде.
 *
 * Серверний компонент: свого стану тут немає, `usePathname` живе всередині
 * `SectionNav`, і робити клієнтською ще й обгортку не було б за що.
 */
export function AppSidebar({ admin = false }: { admin?: boolean }) {
  return (
    <aside className="sticky top-14 hidden h-[calc(100dvh-3.5rem)] w-64 shrink-0 overflow-y-auto border-r px-3 py-6 lg:block">
      <SectionNav admin={admin} label="Розділи" />
    </aside>
  );
}
