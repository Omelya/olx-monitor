"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useRouter } from "next/navigation";
import { FormProvider, useForm } from "react-hook-form";
import { toast } from "sonner";

import { FormAlert } from "@/components/form-alert";
import { SelectField } from "@/components/form/select-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { NotifyFields } from "@/components/watches/notify-fields";
import type { WatchRead } from "@/lib/api/types";
import { formatDecimal } from "@/lib/validation/decimal";
import { LOGIN_ROUTE } from "@/lib/routes";
import { updateWatchAction } from "@/lib/watches/actions";
import { watchErrorCopy } from "@/lib/watches/errors";
import { targetPriceCurrency } from "@/lib/watches/target-currency";
import {
  CHECK_INTERVAL_PRESETS,
  isCheckIntervalPreset,
  watchFormSchema,
  DEFAULT_CHECK_INTERVAL,
  type WatchFormInput,
  type WatchFormValues,
} from "@/lib/validation/watch";
import { useState } from "react";

const INTERVAL_OPTIONS = CHECK_INTERVAL_PRESETS.map(({ value, label }) => ({
  value: String(value),
  label,
}));

/**
 * Редагування стеження просто в картці: період і три прапорці.
 *
 * Окремої сторінки немає навмисно — на відміну від фільтра, тут усього п'ять
 * полів, і забирати людину зі списку заради них означало б втратити контекст
 * (яке саме оголошення вона править).
 *
 * Посилання не редагується: інше посилання — це інше оголошення, тобто інше
 * стеження. Бекенд `url` у `PATCH` і не приймає.
 *
 * ⚠️ Ця форма не показується для стеження зі статусом `deleted`: бекенд
 * прийняв би від нього тільки `is_active` (409 `watch_deleted` на решту), тож
 * картка навіть не дає її відкрити (`watch-card.tsx`).
 *
 * Схема — **та сама**, що у форми створення, разом із правилом «хоча б один
 * прапорець». Поле `url` їй потрібне непорожнім, тож підставляємо посилання
 * оголошення: у `PATCH` воно не поїде (див. `patch` нижче), але правило про
 * прапорці перевіриться тим самим кодом, що й при створенні.
 */
export function WatchEditForm({ watch, onDone }: { watch: WatchRead; onDone: () => void }) {
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<WatchFormInput, unknown, WatchFormValues>({
    resolver: zodResolver(watchFormSchema),
    defaultValues: {
      url: watch.listing.url,
      check_interval_seconds: String(
        isCheckIntervalPreset(watch.check_interval_seconds)
          ? watch.check_interval_seconds
          : // Період поза пресетами міг з'явитися лише зі старих даних; підставляємо
            // типовий, щоб селект не лишився порожнім.
            DEFAULT_CHECK_INTERVAL,
      ),
      notify_price: watch.notify_price,
      notify_content: watch.notify_content,
      notify_removed: watch.notify_removed,
      target_price: formatDecimal(watch.target_price),
    },
  });

  const submit = async (values: WatchFormValues) => {
    setFormError(null);
    // `url` навмисно не передається: у `PATCH` він не приймається, а зміна
    // посилання — це інше стеження, а не правка цього.
    const result = await updateWatchAction(watch.id, {
      check_interval_seconds: values.check_interval_seconds,
      notify_price: values.notify_price,
      notify_content: values.notify_content,
      notify_removed: values.notify_removed,
      // Завжди, і `null` теж: форма показує поточний стан порога цілком, тож
      // порожнє поле означає саме «прибрати», а не «не чіпати». Це єдине поле
      // `PATCH`, де `null` щось означає (`WatchUpdate.changes()` на бекенді).
      target_price: values.target_price,
    });

    if (result.ok) {
      toast.success("Зміни збережено");
      onDone();
      router.refresh();
      return;
    }

    if (result.code === "unauthorized") {
      router.replace(`${LOGIN_ROUTE}?reason=expired`);
      return;
    }

    const copy = watchErrorCopy(result);
    setFormError([copy.message, copy.hint].filter(Boolean).join(" "));
  };

  const { isSubmitting } = form.formState;

  return (
    <FormProvider {...form}>
      <form
        onSubmit={form.handleSubmit(submit)}
        noValidate
        className="mt-4 space-y-6 border-t pt-4"
      >
        <FormAlert message={formError} />

        <FieldGroup>
          <SelectField
            name="check_interval_seconds"
            label="Як часто перевіряти"
            options={INTERVAL_OPTIONS}
          />
        </FieldGroup>

        {/*
          Валюта підпису — та, в якій лежить сам поріг (`target_currency`), а не
          поточна валюта оголошення: коли продавець перевиставив оголошення в
          іншій валюті, ці двоє розходяться, і `listing.currency` підписала б
          старе число новою валютою.
        */}
        <NotifyFields
          currency={targetPriceCurrency({
            targetCurrency: watch.target_currency,
            listingCurrency: watch.listing.currency,
          })}
        />

        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={isSubmitting}>
            {isSubmitting ? <Spinner aria-hidden /> : null}
            {isSubmitting ? "Зберігаємо…" : "Зберегти зміни"}
          </Button>
          <Button type="button" variant="outline" onClick={onDone} disabled={isSubmitting}>
            Скасувати
          </Button>
        </div>
      </form>
    </FormProvider>
  );
}
