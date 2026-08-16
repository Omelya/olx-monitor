import type { Metadata } from "next";

import { EmailTokenPanel } from "@/components/channels/email-token-panel";

export const metadata: Metadata = { title: "Підтвердження адреси — OLX Monitor" };

// Код одноразовий, і кешувати сторінку з ним не можна ні на мить.
export const dynamic = "force-dynamic";

export default async function ConfirmEmailPage({
  searchParams,
}: {
  searchParams: Promise<{ token?: string }>;
}) {
  const { token } = await searchParams;
  return <EmailTokenPanel mode="confirm" token={token?.trim() || null} />;
}
