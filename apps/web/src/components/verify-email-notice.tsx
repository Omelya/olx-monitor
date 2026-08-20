import { ShieldAlertIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { SETTINGS_ROUTE } from "@/lib/routes";

/**
 * Врізка «підтвердіть пошту, щоб створювати» — там, де людина інакше вперлася
 * б у `403 email_not_verified`.
 *
 * Інтонація навмисно приглушена, як у підказки `no_channel` в історії: це не
 * помилка й не поломка, а крок, який ще не зроблено. Червона рамка тут читалася
 * б як «щось зламалося», хоча зламати ще нічого не встигли.
 *
 * **Вихід обов'язковий.** Врізка без кнопки на `/settings` лишає людину з
 * фактом і без дії — а виправити це можна рівно в одному місці.
 *
 * ⚠️ Це підказка, а не межа безпеки: створення однаково перевіряє бекенд
 * (`VerifiedUser` в `app/api/deps.py`). Тут ми лише не ведемо людину до форми,
 * яка гарантовано впаде.
 */
export function VerifyEmailNotice({ children }: { children: React.ReactNode }) {
  return (
    <div className="bg-muted/60 flex flex-col gap-3 rounded-xl px-4 py-3 sm:flex-row sm:items-center">
      <ShieldAlertIcon aria-hidden className="text-muted-foreground size-5 shrink-0" />
      <p className="text-muted-foreground mr-auto text-sm leading-relaxed">{children}</p>
      <ButtonLink href={SETTINGS_ROUTE} variant="outline" size="lg" className="max-sm:w-full">
        Підтвердити пошту
      </ButtonLink>
    </div>
  );
}
