import type { Metadata } from "next";

import { EmailTokenPanel } from "@/components/channels/email-token-panel";

export const metadata: Metadata = { title: "Відписка — OLX Monitor" };

export const dynamic = "force-dynamic";

export default async function UnsubscribeEmailPage({
  searchParams,
}: {
  searchParams: Promise<{ token?: string }>;
}) {
  const { token } = await searchParams;
  return <EmailTokenPanel mode="unsubscribe" token={token?.trim() || null} />;
}
