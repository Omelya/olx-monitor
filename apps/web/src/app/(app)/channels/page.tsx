import { MailIcon } from "lucide-react";
import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { ChannelCard } from "@/components/channels/channel-card";
import { ChannelsEmptyState } from "@/components/channels/channels-empty-state";
import { ConnectEmail } from "@/components/channels/connect-email";
import { ConnectTelegram } from "@/components/channels/connect-telegram";
import { InfoNote } from "@/components/info-note";
import { listChannels } from "@/lib/channels/data";

export const metadata: Metadata = { title: "Сповіщення — OLX Monitor" };

// Стан прив'язки змінюється в Telegram і в пошті, а не тут: кешувати сторінку
// не можна.
export const dynamic = "force-dynamic";

export default async function ChannelsPage() {
  const result = await listChannels();

  if (!result.ok) {
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити канали" />;
  }

  const channels = result.data;
  const has = (type: string) => channels.some((channel) => channel.type === type);

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Сповіщення</h1>
        <p className="text-muted-foreground text-sm">
          Куди надсилати нові оголошення за вашими фільтрами. Каналів може бути кілька — тоді
          сповіщення приходить у кожен.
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

      {channels.length > 0 && !has("telegram") ? (
        <div className="rounded-xl border border-dashed p-4">
          <h2 className="mb-1 font-medium">Додати Telegram</h2>
          <p className="text-muted-foreground mb-4 text-sm">
            Швидше за пошту й без ризику потрапити в спам: бот пише в чат одразу, як фільтр знайде
            новинку.
          </p>
          <ConnectTelegram />
        </div>
      ) : null}

      {!has("email") ? (
        <div className="rounded-xl border border-dashed p-4">
          <h2 className="mb-1 flex items-center gap-2 font-medium">
            <MailIcon aria-hidden className="size-4" />
            {channels.length === 0 ? "Або пошта" : "Додати пошту"}
          </h2>
          <p className="text-muted-foreground mb-4 text-sm">
            Лист із фото, ціною й посиланням. Адресу треба підтвердити — ми надішлемо посилання, і
            доти на неї нічого не піде.
          </p>
          <ConnectEmail />
        </div>
      ) : null}

      <InfoNote>
        Сервіс пише лише про нові оголошення — по одному повідомленню на кожне: заголовок, ціна,
        місто, продавець, час і посилання. Якщо за раз знайдеться багато новинок, вони приходять
        порціями, а листи ще й рідше за повідомлення в Telegram — щоб не потрапити в спам.
      </InfoNote>
    </div>
  );
}
