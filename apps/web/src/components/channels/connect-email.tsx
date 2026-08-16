"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { MailIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { createEmailChannelAction } from "@/lib/channels/actions";
import { LOGIN_ROUTE } from "@/lib/routes";
import {
  emailChannelSchema,
  type EmailChannelInput,
  type EmailChannelValues,
} from "@/lib/validation/channel";

/**
 * Форма «підключити пошту».
 *
 * Каналу після відправки ще немає — є лише лист із посиланням, тож форма
 * змінюється на «перевірте пошту», а не на «готово». Обіцяти підключення до
 * підтвердження було б брехнею: до переходу за посиланням на цю адресу не піде
 * жодного сповіщення.
 */
export function ConnectEmail() {
  const router = useRouter();
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<EmailChannelInput, unknown, EmailChannelValues>({
    resolver: zodResolver(emailChannelSchema),
    defaultValues: { email: "" },
  });

  const onSubmit = async (values: EmailChannelValues) => {
    setFormError(null);
    const result = await createEmailChannelAction(values.email);

    if (!result.ok) {
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Помилку про саму адресу показуємо під полем, решту — над формою.
      if (result.code === "email_already_confirmed") {
        form.setError("email", { message: result.message });
        return;
      }
      setFormError(result.message);
      return;
    }
    setSentTo(result.confirmation.email);
  };

  if (sentTo !== null) {
    return (
      <div className="w-full space-y-3">
        <p role="status" className="text-sm">
          Лист із посиланням надіслано на <b className="break-all">{sentTo}</b>. Перейдіть за
          посиланням — і сповіщення почнуть приходити сюди.
        </p>
        <p className="text-muted-foreground text-sm">
          Немає листа? Перевірте теку «Спам».{" "}
          <button
            type="button"
            onClick={() => {
              setSentTo(null);
              form.reset();
            }}
            className="text-foreground underline underline-offset-4"
          >
            Ввести іншу адресу
          </button>
        </p>
      </div>
    );
  }

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="w-full space-y-4">
        <FormAlert message={formError} />
        <FieldGroup>
          <TextField
            name="email"
            label="Адреса для сповіщень"
            type="email"
            inputMode="email"
            autoComplete="email"
            placeholder="you@example.com"
            description="Ми надішлемо лист із посиланням — доки не підтвердите, нічого не надсилаємо."
          />
        </FieldGroup>
        <Button
          type="submit"
          size="lg"
          disabled={form.formState.isSubmitting}
          className="max-sm:w-full"
        >
          {form.formState.isSubmitting ? (
            <Spinner aria-hidden />
          ) : (
            <MailIcon aria-hidden data-icon="inline-start" />
          )}
          {form.formState.isSubmitting ? "Надсилаємо…" : "Надіслати підтвердження"}
        </Button>
      </form>
    </FormProvider>
  );
}
