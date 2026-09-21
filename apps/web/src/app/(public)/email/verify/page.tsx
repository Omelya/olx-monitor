import type { Metadata } from "next";

import { EmailTokenPanel } from "@/components/email-token-panel";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Підтвердження пошти") };

// Код одноразовий, і кешувати сторінку з ним не можна ні на мить.
export const dynamic = "force-dynamic";

/**
 * Підтвердження пошти **акаунта** за посиланням із листа.
 *
 * Сусідня `/email/confirm` — про іншу річ: там підтверджують адресу, на яку
 * слати сповіщення. Тут — саму скриньку, якою людина входить; без цього в
 * кабінеті нічого не створюється.
 *
 * Маршрут публічний (`PUBLIC_ROUTES` у `lib/routes.ts`) — інакше middleware
 * відкинув би людину на `/login`, а підтвердити стало б неможливо: лист
 * відкривають на телефоні, де сесії немає.
 */
export default async function VerifyEmailPage({
  searchParams,
}: {
  searchParams: Promise<{ token?: string }>;
}) {
  const { token } = await searchParams;
  return <EmailTokenPanel mode="verify" token={token?.trim() || null} />;
}
