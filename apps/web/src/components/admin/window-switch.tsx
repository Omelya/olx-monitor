import { ButtonLink } from "@/components/button-link";
import { WINDOW_OPTIONS } from "@/lib/admin/overview";
import { ADMIN_ROUTE } from "@/lib/routes";

/**
 * Перемикач вікна для групи `polling` — три звичні точки в адресі.
 *
 * **Посилання, а не кнопки з `onClick`.** Вікно живе в `?window_hours=`, тобто
 * в адресі: такий екран можна переслати колезі («глянь, що було за тиждень») і
 * покласти в закладки, а «назад» повертає попереднє вікно, а не виходить зі
 * сторінки. Клієнтський стан не дав би нічого з цього, зате вимагав би
 * власного `"use client"` заради трьох посилань.
 *
 * ⚠️ **Підсвічується вікно з відповіді, а не з адреси.** Бекенд підтягує
 * значення поза діапазоном до межі замість помилки (`?window_hours=999` →
 * 168), тож підсвічувати запитане означало б показувати не те вікно, за яке
 * пораховані числа поруч.
 *
 * ⚠️ Автооновлення тут немає навмисно, і кнопка «оновити» стоїть окремо: цей
 * ендпоїнт не кешується й коштує 4 запити в Postgres плюс 4 читання Redis на
 * виклик. Оновлення за бажанням людини дешевше й чесніше за таймер, який
 * молотить фоном у відкритій вкладці.
 */
export function WindowSwitch({ current }: { current: number }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-muted-foreground text-xs">Вікно:</span>
      {WINDOW_OPTIONS.map(({ hours, label }) => (
        <ButtonLink
          key={hours}
          href={`${ADMIN_ROUTE}?window_hours=${hours}`}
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
