import { MailIcon, WebhookIcon } from "lucide-react";
import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { ChannelCard } from "@/components/channels/channel-card";
import { ChannelsEmptyState } from "@/components/channels/channels-empty-state";
import { ConnectEmail } from "@/components/channels/connect-email";
import { ConnectTelegram } from "@/components/channels/connect-telegram";
import { ConnectWebhook } from "@/components/channels/connect-webhook";
import { PushChannel } from "@/components/channels/push-channel";
import { InfoHint } from "@/components/ui/tooltip";
import { VerifyEmailNotice } from "@/components/verify-email-notice";
import { readMe } from "@/lib/auth/me";
import { pageTitle } from "@/lib/brand";
import { listChannels, readWebPushKey } from "@/lib/channels/data";
import { WHAT_ARRIVES_HINT_LABEL, WHAT_ARRIVES_NOTE } from "@/lib/channels/what-arrives";
import {
  showsWebhookPlanNotice,
  WEBHOOK_PLAN_GRANDFATHERED,
  WEBHOOK_PLAN_REASON,
  WEBHOOK_PLAN_TITLE,
} from "@/lib/channels/webhook-plan";

export const metadata: Metadata = { title: pageTitle("Сповіщення") };

// Стан прив'язки змінюється в Telegram, у пошті й у самому браузері, а не
// тільки тут: кешувати сторінку не можна.
export const dynamic = "force-dynamic";

export default async function ChannelsPage() {
  // Ключ VAPID і профіль читаються паралельно зі списком: вони не залежать від
  // каналів, а послідовні запити тут коштували б зайвих обертів до API на кожне
  // відкриття. `/me` при цьому не додає запиту — його вже зробив layout, і
  // `readMe` бере відповідь із кешу того самого рендеру.
  const [result, publicKey, profile] = await Promise.all([
    listChannels(),
    readWebPushKey(),
    readMe(),
  ]);
  const accountEmail = profile?.email;
  // Гейт на створення каналу — той самий, що на бекенді (`VerifiedUser`).
  // Непрочитаний профіль вважаємо підтвердженим: див. `isEmailVerified`.
  const canConnect = profile === null || profile.emailVerifiedAt !== null;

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
  // Підтверджена пошта акаунта підключається **без листа** (бекенд бачить, що
  // доступ до цієї скриньки вже доведено), і форма має обіцяти саме це.
  const accountEmailVerified = canConnect && Boolean(profile?.emailVerifiedAt);
  // Межа полиці на вебхуку. Непрочитаний профіль — форма, а не врізка: полицю
  // все одно перевіряє бекенд, тож fail-open тут нікому нічого не забирає
  // (`showsWebhookPlanNotice`).
  const webhookOnPaidPlan = showsWebhookPlanNotice(profile?.webhookAllowed);

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        {/*
          🔴 Підказка — СУСІД заголовка, а не його вміст. Кнопка всередині
          `h1` потрапляє в його доступне ім'я, і скрінрідер оголошує
          «Сповіщення Що саме приходить у канал, заголовок» — тобто назва
          сторінки перестає бути назвою сторінки. Те саме ловлять і тести
          (`getByRole("heading", { name: "Сповіщення", exact: true })`).
        */}
        <div className="flex items-center gap-2">
          <h1 className="font-heading text-2xl font-semibold tracking-tight">Сповіщення</h1>
          <InfoHint label={WHAT_ARRIVES_HINT_LABEL}>{WHAT_ARRIVES_NOTE}</InfoHint>
        </div>
        <p className="text-muted-foreground text-sm">
          Куди надсилати нові оголошення. Каналів може бути кілька — тоді сповіщення приходить у
          кожен.
        </p>
      </div>

      {canConnect ? null : (
        <VerifyEmailNotice>
          Щоб підключати канали, підтвердіть пошту акаунта. Уже підключені канали працюють як завжди
          — їх можна перевірити й від&apos;єднати.
        </VerifyEmailNotice>
      )}

      {channels.length === 0 && canConnect ? <ChannelsEmptyState /> : null}

      {linkedChannels.length > 0 ? (
        <div className="space-y-3">
          {linkedChannels.map((channel) => (
            <ChannelCard key={channel.id} channel={channel} />
          ))}
        </div>
      ) : null}

      <PushChannel channels={pushChannels} publicKey={publicKey} canConnect={canConnect} />

      {canConnect && channels.length > 0 && !has("telegram") ? (
        <div className="rounded-xl border border-dashed p-4">
          <h2 className="mb-1 font-medium">Додати Telegram</h2>
          <p className="text-muted-foreground mb-4 text-sm">
            Швидше за пошту й без ризику потрапити в спам: бот пише в чат одразу, як фільтр знайде
            новинку.
          </p>
          <ConnectTelegram />
        </div>
      ) : null}

      {canConnect && !has("email") ? (
        <div className="rounded-xl border border-dashed p-4">
          <h2 className="mb-1 flex items-center gap-2 font-medium">
            <MailIcon aria-hidden className="size-4" />
            {channels.length === 0 ? "Або пошта" : "Додати пошту"}
          </h2>
          <p className="text-muted-foreground mb-4 text-sm">
            Лист із фото, ціною й посиланням. Чужу адресу треба підтвердити — ми надішлемо
            посилання, і доти на неї нічого не піде.
          </p>
          <ConnectEmail accountEmail={emailPrefill} accountEmailVerified={accountEmailVerified} />
        </div>
      ) : null}

      {canConnect && !has("webhook") ? (
        <div className="rounded-xl border border-dashed p-4">
          <h2 className="mb-1 flex items-center gap-2 font-medium">
            <WebhookIcon aria-hidden className="size-4" />
            {webhookOnPaidPlan ? WEBHOOK_PLAN_TITLE : "Додати вебхук"}
          </h2>
          {webhookOnPaidPlan ? (
            // Врізка **замість** форми, а не поверх неї: кнопка, яка
            // гарантовано впреться в `403`, гірша за відсутність кнопки — та
            // сама причина, з якої пошта акаунта не підставляється у форму,
            // коли її вже підключено.
            <div className="text-muted-foreground space-y-2 text-sm" data-testid="webhook-plan">
              <p>{WEBHOOK_PLAN_REASON}</p>
              <p>{WEBHOOK_PLAN_GRANDFATHERED}</p>
            </div>
          ) : (
            <>
              {/*
                Опис каналу тут не повторюється: те саме речення стоїть під
                самим полем адреси (`ConnectWebhook`), і двічі поспіль воно
                лише відсувало форму вниз.
              */}
              <p className="text-muted-foreground mb-4 text-sm">Для власного застосунку.</p>
              <ConnectWebhook />
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
