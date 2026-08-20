"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { CheckIcon, KeyRoundIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { changePasswordAction } from "@/lib/account/actions";
import { LOGIN_ROUTE } from "@/lib/routes";
import {
  PASSWORD_MIN_LENGTH,
  passwordChangeSchema,
  type PasswordChangeInput,
  type PasswordChangeValues,
} from "@/lib/validation/auth";

/**
 * Форма зміни пароля.
 *
 * Успіх показується **словами про наслідок**, а не просто галочкою: зміна
 * пароля розлогінює всі інші пристрої, і про це людина має дізнатися тут, а не
 * з'ясовувати згодом, чому телефон просить увійти знову.
 *
 * Власна сесія при цьому не страждає: бекенд повертає нову пару токенів, і
 * Server Action одразу кладе її в куки (див. `lib/account/actions.ts`). Тому
 * після успіху ми лишаємося на місці — жодного редіректу на `/login`, який
 * виглядав би як «щось зламалося».
 */
export function ChangePasswordForm() {
  const router = useRouter();
  const [done, setDone] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<PasswordChangeInput, unknown, PasswordChangeValues>({
    resolver: zodResolver(passwordChangeSchema),
    defaultValues: { currentPassword: "", newPassword: "", newPasswordConfirm: "" },
  });

  const onSubmit = async (values: PasswordChangeValues) => {
    setFormError(null);
    setDone(false);

    const result = await changePasswordAction(values.currentPassword, values.newPassword);

    if (!result.ok) {
      // Сесія скінчилася до того, як ми дійшли до бекенду, — тут уже нічого не
      // вдієш, окрім чесно відправити на вхід із поясненням.
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      if (result.field) {
        form.setError(result.field, { message: result.message });
        return;
      }
      setFormError(result.message);
      return;
    }

    // Поля чистимо: залишений у них старий пароль — це і сміття в менеджері
    // паролів, і зайва копія секрету в DOM.
    form.reset({ currentPassword: "", newPassword: "", newPasswordConfirm: "" });
    setDone(true);
    // Куки щойно перезаписані новою парою — хай серверні компоненти читають
    // сесію вже з неї.
    router.refresh();
  };

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="space-y-4">
        <FormAlert message={formError} />

        {done ? (
          <p
            role="status"
            className="flex items-start gap-2 rounded-lg border border-emerald-600/30 bg-emerald-600/10 px-3 py-2 text-sm text-emerald-700 dark:text-emerald-400"
          >
            <CheckIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
            <span>
              Пароль змінено. Усі інші пристрої розлогінено — на них треба буде ввійти з новим
              паролем. Цей пристрій лишається в сесії.
            </span>
          </p>
        ) : null}

        <FieldGroup>
          <TextField
            name="currentPassword"
            label="Поточний пароль"
            type="password"
            autoComplete="current-password"
          />
          <TextField
            name="newPassword"
            label="Новий пароль"
            type="password"
            autoComplete="new-password"
            description={`Не коротший за ${PASSWORD_MIN_LENGTH} символів. Довга фраза надійніша за «Пароль1!».`}
          />
          <TextField
            name="newPasswordConfirm"
            label="Повторіть новий пароль"
            type="password"
            autoComplete="new-password"
          />
        </FieldGroup>

        <Button type="submit" disabled={form.formState.isSubmitting} className="max-sm:w-full">
          {form.formState.isSubmitting ? (
            <Spinner aria-hidden />
          ) : (
            <KeyRoundIcon aria-hidden data-icon="inline-start" />
          )}
          {form.formState.isSubmitting ? "Змінюємо…" : "Змінити пароль"}
        </Button>
      </form>
    </FormProvider>
  );
}
