import type { Metadata } from "next";

import { SectionPlaceholder } from "@/components/admin/section-placeholder";

export const metadata: Metadata = { title: "Журнал дій — Адмінка" };

export default function AdminAuditPage() {
  return (
    <SectionPlaceholder title="Журнал адміністративних дій">
      Хто з адміністраторів що зробив і коли: блокування, зміни полиці, видача ролей. Кожен запис
      незмінний і зберігає, до кого дія застосована. Бекенд цього розділу вже готовий — лишився
      інтерфейс.
    </SectionPlaceholder>
  );
}
