import { ShieldAlertIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { SETTINGS_ROUTE } from "@/lib/routes";

/**
 * Екран «адмінка вимагає двофакторної автентифікації».
 *
 * 🔴 **Це не помилка, а крок, який людина може зробити прямо зараз** — і саме
 * тому воно виглядає як інструкція, а не як `403`. Бекенд завів окремий код
 * відмови (`admin_mfa_required`) рівно заради цього екрана: усі інші відмови
 * адмінки навмисно беззмістовні (`admin_required` не розрізняє «ти не адмін» і
 * «такого користувача немає»), а ця одна — інформативна, бо її бачить **лише
 * той, хто вже є адміністратором**, тобто оракулом для стороннього вона стати
 * не може.
 *
 * ⚠️ **Це очікуваний стан після деплою, а не крайній випадок.** Вимога
 * «адмін без 2FA не заходить в адмінку» вводиться на живому сервісі, де
 * наявний суперадмін другого фактора ще не має, — тобто в мить викочування він
 * гарантовано опиняється тут. Показати йому голе «доступу немає» означало б
 * лишити єдиним виходом `scripts/grant_role.py` на сервері; посилання на
 * `/settings` — це і є вихід, і замкненого кола в ньому немає: маршрути
 * підключення 2FA стоять поверх звичайної перевірки й за адмінським гейтом не
 * ховаються.
 */
export function MfaRequired({ message }: { message: string }) {
  return (
    <div className="flex flex-col items-start gap-4 rounded-xl border border-dashed px-6 py-10">
      <div className="flex items-center gap-2">
        <ShieldAlertIcon aria-hidden className="text-muted-foreground size-5 shrink-0" />
        <h1 className="font-heading text-lg font-medium">Потрібна двофакторна автентифікація</h1>
      </div>
      {/* Текст беремо з відповіді бекенда: він уже українською й пояснює
          причину, а власне формулювання поруч розійшлося б із ним при першій
          же зміні вимоги. */}
      <p className="text-muted-foreground max-w-xl text-sm leading-relaxed">{message}</p>
      <p className="text-muted-foreground max-w-xl text-sm leading-relaxed">
        Адмінські дії відкривають чужі дані й роблять незворотні зміни, тож самого пароля для них
        замало. Підключіть другий фактор у налаштуваннях — і поверніться сюди, доступ з&apos;явиться
        одразу.
      </p>
      <ButtonLink href={SETTINGS_ROUTE}>Підключити 2FA в налаштуваннях</ButtonLink>
    </div>
  );
}
