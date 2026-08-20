import { PlusIcon, RadarIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { NEW_FILTER_ROUTE } from "@/lib/routes";

/**
 * Порожній список — це перше, що бачить новий користувач. Тому тут не «нічого
 * немає», а пояснення, що таке фільтр і що робити далі.
 *
 * `canCreate: false` — пошту акаунта ще не підтверджено. Кнопка лишається на
 * місці, але неактивною: вести людину до форми, яка впреться в `403`, гірше,
 * ніж показати, чому саме зараз не можна. Куди йти далі, каже врізка над
 * списком (`VerifyEmailNotice`).
 */
export function FiltersEmptyState({ canCreate = true }: { canCreate?: boolean }) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      <RadarIcon aria-hidden className="text-muted-foreground size-10" />
      <div className="space-y-1">
        <h2 className="font-heading text-lg font-medium">Поки що жодного фільтра</h2>
        <p className="text-muted-foreground mx-auto max-w-md text-sm">
          Фільтр — це збережений пошук на OLX: запит, категорія, місто й діапазон цін. Ми
          перевірятимемо його за розкладом і зберігатимемо нові оголошення, щоб ви не оновлювали
          сторінку вручну.
        </p>
      </div>
      <ButtonLink
        size="lg"
        href={NEW_FILTER_ROUTE}
        aria-disabled={!canCreate}
        title={canCreate ? undefined : "Спершу підтвердіть пошту акаунта"}
        className={canCreate ? undefined : "pointer-events-none opacity-50"}
      >
        <PlusIcon aria-hidden data-icon="inline-start" />
        Створити перший фільтр
      </ButtonLink>
    </div>
  );
}
