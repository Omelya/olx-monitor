"use client";

import { useFormContext, useWatch } from "react-hook-form";

import { CheckboxField } from "@/components/form/checkbox-field";
import { FieldGroup, FieldLegend, FieldSet } from "@/components/ui/field";
import { hasAnyNotification } from "@/lib/validation/watch";

/**
 * Три прапорці: про що сповіщати.
 *
 * ⚠️ **Зняття всіх трьох показується тут, до відправки.** Бекенд відхиляє таке
 * стеження (409 `watch_no_notifications`), і ТЗ вимагає сказати про це в формі,
 * а не червоною помилкою після запиту: стеження, яке мовчить про все, людина
 * складає не зі зла, а просто знімаючи прапорці по одному — і має побачити
 * наслідок у той момент, коли зняла останній.
 *
 * Тон — приглушена підказка, а не `FieldError`: поки форму не відправили,
 * це ще не помилка, а стан, який видно й так. Червоним воно стане тоді, коли
 * людина таки натисне кнопку (zod-схема, `path: ["notify_price"]`).
 */
export function NotifyFields() {
  const { control } = useFormContext();
  const values = useWatch({
    control,
    name: ["notify_price", "notify_content", "notify_removed"],
  });
  const [notifyPrice, notifyContent, notifyRemoved] = values as [boolean, boolean, boolean];
  const silent = !hasAnyNotification({
    notify_price: notifyPrice,
    notify_content: notifyContent,
    notify_removed: notifyRemoved,
  });

  return (
    <FieldSet>
      <FieldLegend>Про що сповіщати</FieldLegend>
      <FieldGroup>
        <CheckboxField
          name="notify_price"
          label="Ціна змінилася"
          description="І вниз, і вгору — про підвищення теж варто знати."
        />
        <CheckboxField
          name="notify_content"
          label="Змінився опис або заголовок"
          description="Одна подія на двох: продавці часто правлять і те, і те разом."
        />
        <CheckboxField name="notify_removed" label="Оголошення зняли або воно повернулося" />

        {silent ? (
          <p className="bg-muted/60 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
            Оберіть хоча б одну подію — інакше стеження мовчатиме про все, а перевірки все одно
            триватимуть.
          </p>
        ) : null}
      </FieldGroup>
    </FieldSet>
  );
}
