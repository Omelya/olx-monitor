"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { InfoIcon, PlusIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";
import { toast } from "sonner";

import { FormAlert } from "@/components/form-alert";
import { SelectField } from "@/components/form/select-field";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { NotifyFields } from "@/components/watches/notify-fields";
import { LOGIN_ROUTE, watchAnchor } from "@/lib/routes";
import { createWatchAction } from "@/lib/watches/actions";
import { watchErrorCopy, type WatchErrorCopy } from "@/lib/watches/errors";
import {
  CHECK_INTERVAL_PRESETS,
  DEFAULT_CHECK_INTERVAL,
  watchFormSchema,
  type WatchFormInput,
  type WatchFormValues,
} from "@/lib/validation/watch";

const INTERVAL_OPTIONS = CHECK_INTERVAL_PRESETS.map(({ value, label }) => ({
  value: String(value),
  label,
}));

/**
 * Форма створення стеження.
 *
 * ## Помилки — головна робота цієї форми
 *
 * Бекенд розвів причини на машиночитні коди, і форма приймає рішення **за
 * `code`**, а не за текстом (`lib/watches/errors.ts`). Від коду залежить не
 * лише текст, а й **куди** його показати — і це три різні місця:
 *
 * * `field` — під полем посилання, червоним: людина вставила не те
 *   (сторінка пошуку, чужа країна, пошкоджений код);
 * * `form` — банером угорі, червоним: ввели правильно, але зробити не можна
 *   (дубль, ліміт, оголошення вже зняте);
 * * `notice` — приглушеною врізкою: людина не винна взагалі (503 від OLX,
 *   429 «забагато спроб»). Червоне тут брехало б про причину.
 *
 * Остання інтонація — та сама, що в `filter-warnings.tsx` і `no_channel` в
 * історії: приглушено там, де нічого не зламано.
 *
 * ⚠️ `watch_already_exists` окремо: бекенд кладе id наявного стеження в
 * `details`, і форма перетворює його на посилання «відкрити наявне» — інакше
 * повідомлення було б глухим кутом.
 */
export function WatchForm() {
  const router = useRouter();
  // Відмова тримається розібраною, а не рядком: від тону залежить, який з
  // трьох блоків нижче її покаже.
  const [failure, setFailure] = useState<WatchErrorCopy | null>(null);

  const form = useForm<WatchFormInput, unknown, WatchFormValues>({
    resolver: zodResolver(watchFormSchema),
    defaultValues: {
      url: "",
      check_interval_seconds: String(DEFAULT_CHECK_INTERVAL),
      notify_price: true,
      notify_content: true,
      notify_removed: true,
      target_price: "",
    },
  });

  const submit = async () => {
    setFailure(null);
    // У дію їдуть сирі значення форми: вона валідує їх тією самою zod-схемою
    // ще раз, уже на сервері.
    const result = await createWatchAction(form.getValues());

    if (result.ok) {
      toast.success("Стеження створено", {
        description: result.watch.listing.title,
      });
      form.reset();
      router.refresh();
      return;
    }

    if (result.code === "unauthorized") {
      router.replace(`${LOGIN_ROUTE}?reason=expired`);
      return;
    }

    // Помилки полів від zod (порожнє посилання, знято всі три прапорці)
    // осідають під своїми полями — код тут завжди `validation_error`.
    if (result.code === "validation_error" && Object.keys(result.fieldErrors).length > 0) {
      for (const [field, message] of Object.entries(result.fieldErrors)) {
        form.setError(field as keyof WatchFormInput, { message });
      }
      return;
    }

    const copy = watchErrorCopy(result);
    if (copy.tone === "field") {
      // Під самим полем: виправляти треба рівно те, що в ньому.
      form.setError("url", { message: [copy.message, copy.hint].filter(Boolean).join(" ") });
      return;
    }
    setFailure(copy);
  };

  const { isSubmitting } = form.formState;

  return (
    <FormProvider {...form}>
      <form
        onSubmit={form.handleSubmit(submit)}
        noValidate
        className="bg-card space-y-6 rounded-xl border p-4 sm:p-6"
      >
        {failure?.tone === "form" ? (
          <div className="space-y-2">
            <FormAlert message={[failure.message, failure.hint].filter(Boolean).join(" ")} />
            {failure.existingWatchId !== undefined ? (
              // Не глухий кут: id наявного стеження приїхав у `details`.
              <p className="text-sm">
                <Link
                  href={watchAnchor(failure.existingWatchId)}
                  className="underline underline-offset-2"
                >
                  Відкрити наявне стеження
                </Link>
              </p>
            ) : null}
          </div>
        ) : null}

        {failure?.tone === "notice" ? (
          // Не червоне навмисно: мовчить чужий API або спрацював наш власний
          // ліміт частоти — людина тут ні до чого й нічого не ламала.
          <p className="bg-muted/60 text-muted-foreground flex items-start gap-2 rounded-lg px-3 py-2 text-xs leading-relaxed">
            <InfoIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
            <span>
              {failure.message}
              {failure.hint ? ` ${failure.hint}` : null}
            </span>
          </p>
        ) : null}

        <FieldGroup>
          <TextField
            name="url"
            label="Посилання на оголошення"
            inputMode="url"
            autoComplete="off"
            placeholder="https://www.olx.ua/d/uk/obyavlenie/…"
            description="Скопіюйте адресу самого оголошення з OLX — не сторінки пошуку чи категорії."
          />
          <SelectField
            name="check_interval_seconds"
            label="Як часто перевіряти"
            options={INTERVAL_OPTIONS}
            hint="Періоди фіксовані: кожна перевірка — це окреме звернення до OLX, і ходимо ми туди обережно."
          />
        </FieldGroup>

        <NotifyFields />

        <Button type="submit" size="lg" disabled={isSubmitting}>
          {isSubmitting ? (
            <Spinner aria-hidden />
          ) : (
            <PlusIcon aria-hidden data-icon="inline-start" />
          )}
          {isSubmitting ? "Створюємо…" : "Стежити за оголошенням"}
        </Button>
      </form>
    </FormProvider>
  );
}
