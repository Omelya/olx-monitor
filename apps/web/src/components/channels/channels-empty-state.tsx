import { BellOffIcon } from "lucide-react";

import { ConnectTelegram } from "@/components/channels/connect-telegram";

/**
 * Поки не підключено жодного каналу, сервіс мовчить — і це головне, що треба
 * тут пояснити. Тому не «каналів немає», а що станеться після підключення.
 *
 * Telegram тут єдиною кнопкою навмисно: він підключається одним натисканням і
 * без підтвердження адреси. Пошта пропонується нижче на сторінці окремим
 * блоком — там є форма, і в порожньому стані вона змагалася б за увагу з
 * головною дією.
 */
export function ChannelsEmptyState() {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      <BellOffIcon aria-hidden className="text-muted-foreground size-10" />
      <div className="space-y-1">
        <h2 className="font-heading text-lg font-medium">Сповіщення ще нікуди не йдуть</h2>
        <p className="text-muted-foreground mx-auto max-w-md text-sm">
          Підключіть Telegram — і щойно фільтр знайде нове оголошення, воно прилетить у чат із
          ботом: із ціною, містом і посиланням. Перевіряти сайт вручну більше не доведеться.
        </p>
      </div>
      <ConnectTelegram />
    </div>
  );
}
