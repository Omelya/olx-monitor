"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import type { TelegramLinkRead } from "@/lib/api/types";
import { CHANNELS_ROUTE } from "@/lib/routes";

/**
 * Дії над каналами сповіщень. Виконуються на сервері — токен лишається в
 * httpOnly-куці й до браузера не потрапляє.
 *
 * Код прив'язки видається **дією, а не під час рендеру сторінки**: він
 * одноразовий і живий лічені хвилини, тож генерувати його на кожне відкриття
 * сторінки означало б гасити той, за яким людина щойно пішла в Telegram.
 */

export type LinkTokenResult =
  { ok: true; link: TelegramLinkRead } | { ok: false; code: string; message: string };

export type VoidResult = { ok: true } | { ok: false; code: string; message: string };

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
