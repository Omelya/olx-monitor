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
 * Для чужої адреси каналу після відправки ще немає — є лише лист із
 * посиланням, тож форма змінюється на «перевірте пошту», а не на «готово».
 * Обіцяти підключення до підтвердження було б брехнею: до переходу за
 * посиланням на цю адресу не піде жодного сповіщення.
 *
 * `accountEmail` — адреса, якою людина увійшла; сторінка передає її пропом, бо
 * компонент клієнтський і сесії не бачить. Підставлену адресу видно й словами в
 * описі поля — інакше вона виглядала б як щось, що ввели за людину без спитку.
 *
 * `accountEmailVerified` міняє **обіцянку форми**, а не її вигляд: для
 * підтвердженої пошти акаунта листа не буде взагалі — канал з'явиться одразу
 * (доступ до цієї скриньки вже доведено підтвердженням акаунта, див.
 * `app/services/email_link.py`). Для будь-якої іншої адреси все як було: лист
 * і перехід за посиланням.
 */
export function ConnectEmail({
  accountEmail,
  accountEmailVerified = false,
}: {
  accountEmail?: string;
  accountEmailVerified?: boolean;
}) {
  const router = useRouter();
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  // Чи стоїть у полі підставлена адреса акаунта. Керує лише текстом опису й
  // кнопкою-перемикачем: саме значення поля живе в react-hook-form.
  const [usingAccountEmail, setUsingAccountEmail] = useState(Boolean(accountEmail));

  const form = useForm<EmailChannelInput, unknown, EmailChannelValues>({
    resolver: zodResolver(emailChannelSchema),
    defaultValues: { email: accountEmail ?? "" },
  });

  /** Перемкнути поле між поштою акаунта й довільною адресою. */
  const switchAccountEmail = (enabled: boolean) => {
    setUsingAccountEmail(enabled);
    form.clearErrors("email");
    form.setValue("email", enabled ? (accountEmail ?? "") : "", { shouldDirty: true });
    form.setFocus("email");
  };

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
    if (result.confirmation.confirmed) {
      // Листа не було — канал уже є. Сторінка має показати його карткою, а не
      // «перевірте пошту»: перевіряти нічого.
      router.refresh();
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
              // Одну адресу вже спробували — друга напевно інша, тож поле
              // лишається порожнім, а не з поштою акаунта.
              form.reset({ email: "" });
              setUsingAccountEmail(false);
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
            description={
              usingAccountEmail ? (
                <>
                  Підставили пошту вашого акаунта.{" "}
                  {accountEmailVerified
                    ? "Вона вже підтверджена, тому листа не буде — сповіщення почнуть приходити одразу."
                    : "Ми все одно надішлемо лист із посиланням — доки не підтвердите, нічого не надсилаємо."}{" "}
                  <button
                    type="button"
                    onClick={() => switchAccountEmail(false)}
                    className="text-foreground underline underline-offset-4"
                  >
                    Ввести іншу адресу
                  </button>
                </>
              ) : (
                <>
                  Ми надішлемо лист із посиланням — доки не підтвердите, нічого не надсилаємо.
                  {accountEmail ? (
                    <>
                      {" "}
                      <button
                        type="button"
                        onClick={() => switchAccountEmail(true)}
                        className="text-foreground underline underline-offset-4"
                      >
                        Використати пошту акаунта
                      </button>
                    </>
                  ) : null}
                </>
              )
            }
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
          {submitLabel(form.formState.isSubmitting, usingAccountEmail && accountEmailVerified)}
        </Button>
      </form>
    </FormProvider>
  );
}

/** Підпис кнопки: «надіслати лист» чи «підключити одразу» — це різні обіцянки. */
function submitLabel(submitting: boolean, direct: boolean): string {
  if (submitting) {
    return direct ? "Підключаємо…" : "Надсилаємо…";
  }
  return direct ? "Підключити пошту" : "Надіслати підтвердження";
}
