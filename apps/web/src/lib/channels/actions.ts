"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate, apiPublic } from "@/lib/api/server";
import type {
  EmailConfirmationRead,
  NotificationChannelRead,
  TelegramLinkRead,
  WebPushSubscriptionCreate,
} from "@/lib/api/types";
import { CHANNELS_ROUTE } from "@/lib/routes";

/**
 * Дії над каналами сповіщень. Виконуються на сервері — токен лишається в
 * httpOnly-куці й до браузера не потрапляє.
 *
 * Код прив'язки видається **дією, а не під час рендеру сторінки**: він
 * одноразовий і живий лічені хвилини, тож генерувати його на кожне відкриття
 * сторінки означало б гасити той, за яким людина щойно пішла в Telegram.
 *
 * Дві останні дії — підтвердження пошти й відписка — ходять в API **без
 * токена** (`apiPublic`): їх викликають зі сторінок за посиланням із листа, де
 * жодної сесії немає.
 */

export type LinkTokenResult =
  { ok: true; link: TelegramLinkRead } | { ok: false; code: string; message: string };

export type VoidResult = { ok: true } | { ok: false; code: string; message: string };

export type EmailConfirmationResult =
  { ok: true; confirmation: EmailConfirmationRead } | { ok: false; code: string; message: string };

export type EmailAddressResult =
  { ok: true; email: string | null } | { ok: false; code: string; message: string };

export type WebPushChannelResult =
  { ok: true; channel: NotificationChannelRead } | { ok: false; code: string; message: string };

function toFailure(failure: ApiFailure): { ok: false; code: string; message: string } {
  return { ok: false, code: failure.code, message: failure.message };
}

export async function createTelegramLinkAction(): Promise<LinkTokenResult> {
  const result = await apiMutate((client) => client.POST("/channels/telegram/link-token"));

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true, link: result.data };
}

export async function sendChannelTestAction(channelId: number): Promise<VoidResult> {
  const result = await apiMutate((client) =>
    client.POST("/channels/{channel_id}/test", {
      params: { path: { channel_id: channelId } },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  // Успішна перевірка вмикає вимкнений канал назад — стан на сторінці треба оновити.
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true };
}

export async function createEmailChannelAction(email: string): Promise<EmailConfirmationResult> {
  const result = await apiMutate((client) => client.POST("/channels/email", { body: { email } }));

  if (!result.ok) {
    return toFailure(result.failure);
  }
  return { ok: true, confirmation: result.data };
}

export async function confirmEmailAction(token: string): Promise<EmailAddressResult> {
  const result = await apiPublic((client) =>
    client.POST("/channels/email/confirm", { body: { token } }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  // Канал щойно з'явився — сторінка каналів має показати його, якщо людина
  // підтверджувала адресу в тому ж браузері, де залогінена.
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true, email: result.data.email };
}

export async function unsubscribeEmailAction(token: string): Promise<EmailAddressResult> {
  const result = await apiPublic((client) =>
    client.POST("/channels/email/unsubscribe", { body: { token } }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true, email: result.data.email ?? null };
}

/**
 * Підписка браузера на push.
 *
 * `subscription` — це дослівно `pushManager.subscribe().toJSON()`, і саме в
 * такому вигляді воно їде далі: перекладати Push API у «наші» імена означало б
 * тримати мапінг, який ніколи не знадобиться.
 *
 * Ідемпотентно за `endpoint`: повторний виклик із тим самим браузером не
 * створює другий канал, а вимкнений — вмикає назад.
 */
export async function subscribeWebPushAction(
  subscription: WebPushSubscriptionCreate,
): Promise<WebPushChannelResult> {
  const result = await apiMutate((client) =>
    client.POST("/channels/webpush", { body: subscription }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true, channel: result.data };
}

/**
 * Відписка браузера від push.
 *
 * Окремий маршрут, а не `DELETE /channels/{id}`, бо браузер знає про себе
 * тільки `endpoint`: id каналу він побачив би лише зі списку, а відписатися
 * має вміти й тоді, коли список не завантажився.
 */
export async function unsubscribeWebPushAction(endpoint: string): Promise<VoidResult> {
  const result = await apiMutate((client) =>
    client.POST("/channels/webpush/unsubscribe", { body: { endpoint } }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true };
}

export async function disconnectChannelAction(channelId: number): Promise<VoidResult> {
  const result = await apiMutate((client) =>
    client.DELETE("/channels/{channel_id}", {
      params: { path: { channel_id: channelId } },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(CHANNELS_ROUTE);
  return { ok: true };
}
