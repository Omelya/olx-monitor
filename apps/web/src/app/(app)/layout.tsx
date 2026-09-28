import { AppSidebar } from "@/components/app-sidebar";
import { SiteHeader } from "@/components/site-header";
import { readMe } from "@/lib/auth/me";
import { isModerator } from "@/lib/auth/roles";

/**
 * Каркас авторизованої частини. Доступ стереже middleware — тут лишається
 * показати, під ким зайшли, і дати навігацію по розділах.
 *
 * 🔴 **Каркас ширший за контент, і це дві різні межі — навмисно.** Постійному
 * sidebar потрібні свої 256px, і якби стеля лишилася `max-w-3xl` (768px), на
 * текст після нього лишилося б 512px — вужче за читабельну колонку. Тому
 * зовнішній каркас піднятий до `max-w-7xl` (1280px), а `<main>` усередині
 * тримає власний `max-w-3xl`: сторінки розділів не розтягуються на весь
 * монітор, як не розтягувалися й раніше.
 *
 * Тобто широка тут **розкладка**, а не рядок тексту. Це дослівно та сама
 * домовленість, що в `(admin)/layout.tsx`, тільки там контенту дозволено
 * зайняти всю ширину: адмінські розділи — це таблиці, яким тіснота шкодить, а
 * форма фільтра від зайвих пікселів лише програє.
 *
 * `lg:mx-0` на `<main>`: доки sidebar схований (до 1024px), контент центрується
 * сам, а поруч із sidebar центрувати його вже не треба — інакше колонка
 * відпливала б від панелі в порожнечу праворуч.
 */
export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const me = await readMe();

  return (
    <div className="flex min-h-dvh flex-col">
      <SiteHeader email={me?.email} role={me?.role} />
      <div className="mx-auto flex w-full max-w-7xl flex-1">
        <AppSidebar admin={isModerator(me?.role)} />
        <main className="mx-auto w-full max-w-3xl flex-1 px-4 py-6 pb-16 lg:mx-0">{children}</main>
      </div>
    </div>
  );
}
