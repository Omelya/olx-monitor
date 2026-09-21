import { WifiOffIcon } from "lucide-react";
import type { Metadata } from "next";

import { OfflineRetry } from "@/components/pwa/offline-retry";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Немає зв'язку") };

/**
 * Сторінка, яку показує service worker, коли мережі немає.
 *
 * Вона **статична за визначенням**: лежить у кеші браузера й малюється без
 * жодного запиту. Тому тут немає ні шапки з поштою користувача, ні списку
 * фільтрів — усе це потребує API, а він у цей момент недосяжний. Спроба
 * показати «щось із кешу» була б гіршою за чесне «зв'язку немає»: людина
 * дивилася б на вчорашні знахідки й вважала, що сервіс мовчить.
 *
 * Друга половина повідомлення — про сповіщення, і вона тут головна. Людина,
 * яка відкрила застосунок у метро, має піти зі знанням, що моніторинг не
 * зупинився: фільтри перевіряються на сервері, і push прилетить, щойно
 * з'явиться мережа.
 */
export default function OfflinePage() {
  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-md flex-col items-center justify-center gap-6 px-4 text-center">
      <WifiOffIcon aria-hidden className="text-muted-foreground size-12" />
      <div className="space-y-2">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Немає зв&apos;язку</h1>
        <p className="text-muted-foreground text-sm leading-relaxed">
          Ця сторінка показує дані з сервера, а до нього зараз не достукатися. Перевірте підключення
          й спробуйте ще раз.
        </p>
      </div>
      <OfflineRetry />
      <p className="text-muted-foreground text-xs leading-relaxed">
        Моніторинг при цьому не зупинився: фільтри перевіряються на сервері, і сповіщення про нові
        оголошення прийдуть, щойно з&apos;явиться мережа.
      </p>
    </main>
  );
}
