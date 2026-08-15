import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { ChannelCard } from "@/components/channels/channel-card";
import { ChannelsEmptyState } from "@/components/channels/channels-empty-state";
import { InfoNote } from "@/components/info-note";
import { listChannels } from "@/lib/channels/data";

export const metadata: Metadata = { title: "Сповіщення — OLX Monitor" };

// Стан прив'язки змінюється в Telegram, а не тут: кешувати сторінку не можна.
export const dynamic = "force-dynamic";

export default async function ChannelsPage() {
  const result = await listChannels();

  if (!result.ok) {
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити канали" />;
  }

  const channels = result.data;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Сповіщення</h1>
        <p className="text-muted-foreground text-sm">
          Куди надсилати нові оголошення за вашими фільтрами.
        </p>
      </div>

      {channels.length === 0 ? (
        <ChannelsEmptyState />
      ) : (
        <div className="space-y-3">
          {channels.map((channel) => (
            <ChannelCard key={channel.id} channel={channel} />
          ))}
        </div>
      )}

      <InfoNote>
        Бот пише лише про нові оголошення — по одному повідомленню на кожне: заголовок, ціна, місто,
        продавець, час і посилання. Якщо за раз знайдеться багато новинок, вони приходять порціями,
        щоб Telegram не обмежив бота.
      </InfoNote>
    </div>
  );
}
