import type { Metadata } from "next";

import { SectionPlaceholder } from "@/components/admin/section-placeholder";

export const metadata: Metadata = { title: "Підозрілі — Адмінка" };

export default function AdminSuspiciousPage() {
  return (
    <SectionPlaceholder title="Підозрілі акаунти">
      Акаунти, які антифрод оцінив як підозрілі, зі скорингом і причинами: багато реєстрацій з
      однієї адреси, збіги пристроїв, нетипові сплески. Бекенд цього розділу вже готовий — лишився
      інтерфейс.
    </SectionPlaceholder>
  );
}
