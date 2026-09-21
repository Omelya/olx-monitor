import type { Metadata } from "next";

import { EmailTokenPanel } from "@/components/email-token-panel";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Підтвердження адреси") };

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
