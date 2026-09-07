import { ButtonLink } from "@/components/button-link";
import { SUSPICIOUS_WINDOW_OPTIONS, suspiciousWindowHref } from "@/lib/admin/suspicious-params";

/**
 * Перемикач вікна скорингу — три точки в адресі.
 *
 * Посилання, а не кнопки з `onClick`: вікно живе в `?window_hours=`, тож зріз
 * пересилається й переживає «назад». Той самий підхід, що в перемикачі
 * дашборда (`window-switch.tsx`).
 *
 * ⚠️ **Підсвічується вікно з відповіді, а не з адреси.** Бекенд підрізає
 * значення стелею (`ANTIFRAUD_MAX_WINDOW_HOURS`) і повертає фактичне в
 * `window_hours`; підсвічувати запитане означало б показувати не те вікно, за
 * яке пораховані підстави поруч.
 *
 * ⚠️ **Ширше вікно не робить перелік повнішим.** Усі чотири сигнали — це
 * сплески, а на тижневому вікні сплеск розмивається у фон. Тому доба стоїть
 * першою і вона ж дефолт.
 */
export function SuspiciousWindowSwitch({ current }: { current: number }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-muted-foreground text-xs">Вікно:</span>
      {SUSPICIOUS_WINDOW_OPTIONS.map(({ hours, label }) => (
        <ButtonLink
          key={hours}
          href={suspiciousWindowHref(hours)}
          variant={hours === current ? "default" : "outline"}
          size="sm"
          aria-current={hours === current ? "true" : undefined}
        >
          {label}
        </ButtonLink>
      ))}
    </div>
  );
}
