import { MailIcon } from "lucide-react";
import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { ChannelCard } from "@/components/channels/channel-card";
import { ChannelsEmptyState } from "@/components/channels/channels-empty-state";
import { ConnectEmail } from "@/components/channels/connect-email";
import { ConnectTelegram } from "@/components/channels/connect-telegram";
import { PushChannel } from "@/components/channels/push-channel";
import { InfoNote } from "@/components/info-note";
import { readAccountEmail } from "@/lib/auth/me";
import { listChannels, readWebPushKey } from "@/lib/channels/data";

export const metadata: Metadata = { title: "Сповіщення — OLX Monitor" };

// Стан прив'язки змінюється в Telegram, у пошті й у самому браузері, а не
// тільки тут: кешувати сторінку не можна.
export const dynamic = "force-dynamic";

export default async function ChannelsPage() {
  // Ключ VAPID і пошта акаунта читаються паралельно зі списком: вони не
  // залежать від каналів, а послідовні запити тут коштували б зайвих обертів до
  // API на кожне відкриття. `/me` при цьому не додає запиту — його вже зробив
  // layout, і `readAccountEmail` бере відповідь із кешу того самого рендеру.
  const [result, publicKey, accountEmail] = await Promise.all([
    listChannels(),
    readWebPushKey(),
    readAccountEmail(),
  ]);

  if (!result.ok) {
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити канали" />;
  }

  const channels = result.data;
  const has = (type: string) => channels.some((channel) => channel.type === type);
  // Push-канали не малюються звичайною карткою: їх у людини стільки, скільки
  // браузерів, і впізнати серед них поточний уміє тільки клієнт (див.
  // `PushChannel`).
  const pushChannels = channels.filter((channel) => channel.type === "webpush");
  const linkedChannels = channels.filter((channel) => channel.type !== "webpush");

  // Пошту акаунта підставляємо у форму тільки якщо вона ще нікуди не підключена:
  // на вже підтверджену адресу бекенд відповість `email_already_confirmed`, і
  // пропонувати натиснути кнопку, яка гарантовано впреться в помилку, — гірше,
  // ніж не пропонувати нічого. Порівняння в нижньому регістрі: саме так адреса
  // нормалізується при збереженні.
  const connectedEmails = new Set(
    channels.flatMap((channel) =>
      channel.type === "email" && channel.email ? [channel.email.toLowerCase()] : [],
    ),
  );
  const emailPrefill =
    accountEmail && !connectedEmails.has(accountEmail.toLowerCase()) ? accountEmail : undefined;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Сповіщення</h1>
        <p className="text-muted-foreground text-sm">
          Куди надсилати нові оголошення за вашими фільтрами. Каналів може бути кілька — тоді
          сповіщення приходить у кожен.
        </p>
      </div>

      {channels.length === 0 ? <ChannelsEmptyState /> : null}

      {linkedChannels.length > 0 ? (
        <div className="space-y-3">
          {linkedChannels.map((channel) => (
            <ChannelCard key={channel.id} channel={channel} />
          ))}
        </div>
      ) : null}

      <PushChannel channels={pushChannels} publicKey={publicKey} />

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
          <ConnectEmail accountEmail={emailPrefill} />
        </div>
      ) : null}

      <InfoNote>
        Сервіс пише лише про нові оголошення — по одному повідомленню на кожне: заголовок, ціна,
        місто, продавець, час і посилання. Якщо за раз знайдеться багато новинок, вони приходять
        порціями, а листи ще й рідше за повідомлення в Telegram — щоб не потрапити в спам. У push
        коротше: заголовок, ціна, місто й посилання — більше туди просто не влізає.
      </InfoNote>
    </div>
  );
}
