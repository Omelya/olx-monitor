import type { Metadata } from "next";

import { EmailTokenPanel } from "@/components/email-token-panel";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Відписка") };

export const dynamic = "force-dynamic";

export default async function UnsubscribeEmailPage({
  searchParams,
}: {
  searchParams: Promise<{ token?: string }>;
}) {
  const { token } = await searchParams;
  return <EmailTokenPanel mode="unsubscribe" token={token?.trim() || null} />;
}
