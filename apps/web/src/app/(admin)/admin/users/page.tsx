import type { Metadata } from "next";

import { SectionPlaceholder } from "@/components/admin/section-placeholder";

export const metadata: Metadata = { title: "Користувачі — Адмінка" };

export default function AdminUsersPage() {
  return (
    <SectionPlaceholder title="Користувачі">
      Список користувачів із пошуком, картка окремої людини, блокування й розблокування, зміна
      полиці та видача ролей. Бекенд цього розділу вже готовий — лишився інтерфейс.
    </SectionPlaceholder>
  );
}
