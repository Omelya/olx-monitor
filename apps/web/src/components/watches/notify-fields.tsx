"use client";

import { useFormContext, useWatch } from "react-hook-form";

import { CheckboxField } from "@/components/form/checkbox-field";
import { TextField } from "@/components/form/text-field";
import { FieldGroup, FieldLegend, FieldSet } from "@/components/ui/field";
import { hasAnyNotification, hasIdleTargetPrice } from "@/lib/validation/watch";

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
 *
 * ## Цільова ціна
 *
 * Поле «нижче ніж» стоїть **під прапорцем ціни, а не окремою секцією**, і це не
 * верстка: поріг не вмикає сповіщень, він їх глушить (див.
 * `apps/api/app/models/listing_watch.py`). Поставити його поруч із «Ціна
 * змінилася» — єдиний спосіб показати цю залежність, не пояснюючи її текстом.
 * Коли прапорець знято, а поріг вписаний, форма каже про це приглушеною
 * підказкою: помилки тут немає, є марне налаштування.
 *
 * `currency` приходить пропом, бо у форми **створення** її взяти нізвідки —
 * оголошення ще не вибрано. Тоді підпис каже «у валюті оголошення»; у формі
 * редагування підставляється валюта, в якій поріг **зберігається**
 * (`targetPriceCurrency()`), а не та, в якій оголошення коштує зараз — після
 * перевиставлення в іншій валюті це різні речі.
 */
export function NotifyFields({ currency }: { currency?: string | null }) {
  const { control } = useFormContext();
  const values = useWatch({
    control,
    name: ["notify_price", "notify_content", "notify_removed", "target_price"],
  });
  const [notifyPrice, notifyContent, notifyRemoved, targetPrice] = values as [
    boolean,
    boolean,
    boolean,
    string | undefined,
  ];
  const silent = !hasAnyNotification({
    notify_price: notifyPrice,
    notify_content: notifyContent,
    notify_removed: notifyRemoved,
  });
  const idleTarget = hasIdleTargetPrice({
    notify_price: notifyPrice,
    target_price: targetPrice,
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
        <div className="pl-6">
          <TextField
            name="target_price"
            label={currency ? `Цільова ціна, ${currency}` : "Цільова ціна"}
            inputMode="decimal"
            placeholder="20000"
            description={
              currency
                ? `Писати про зміну ціни, лише поки вона не вища за це число (у ${currency} — валюті самого порога). Порожнє — про будь-яку зміну.`
                : "Писати про зміну ціни, лише поки вона не вища за це число — у валюті самого оголошення. Порожнє — про будь-яку зміну."
            }
          />
          {idleTarget ? (
            <p className="bg-muted/60 text-muted-foreground mt-2 rounded-lg px-3 py-2 text-xs leading-relaxed">
              Поріг нічого не змінить, поки знято «Ціна змінилася»: він глушить сповіщення про ціну,
              а не вмикає їх.
            </p>
          ) : null}
        </div>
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
