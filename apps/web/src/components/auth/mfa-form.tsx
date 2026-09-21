"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { KeyRoundIcon, SmartphoneIcon } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { BRAND } from "@/lib/brand";
import { DEFAULT_AUTHED_ROUTE, LOGIN_ROUTE, safeNextPath } from "@/lib/routes";
import { mfaCodeSchema, type MfaCodeInput, type MfaCodeValues } from "@/lib/validation/mfa";

import { submitAuthForm } from "./auth-submit";

/**
 * Другий крок входу: код із застосунку або код відновлення.
 *
 * **Челенджа тут немає й бути не може.** Він лежить у httpOnly-куці, яку
 * поставив Route Handler входу, і JS у браузері її не бачить — форма надсилає
 * рівно те, що знає людина. Тому в неї немає жодного props: усе, що потрібно
 * для другого кроку, або в куці, або в цьому полі.
 *
 * **Перемикач «код відновлення» міняє не запит, а підказку.** У бекенд обидва
 * коди їдуть одним полем (див. `lib/validation/mfa.ts`): різниця тільки в
 * тому, що людина шукає — шість цифр у застосунку чи аркуш із `XXXX-XXXX`.
 * Робити з цього два різні запити означало б завести на клієнті знання про
 * формат кодів, якого в нього немає й не має бути.
 *
 * **Протермінований челендж веде на `/login`, а не показує помилку на місці.**
 * Доводити другий фактор більше нічим, і єдине чесне, що тут можна
 * запропонувати, — почати вхід із пароля. Залишити людину на екрані, який
 * відповідає помилкою на будь-який правильний код, було б знущанням.
 */
export function MfaForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [formError, setFormError] = useState<string | null>(null);
  /** Що саме людина вводить — від цього залежать підписи, а не запит. */
  const [recovery, setRecovery] = useState(false);

  const form = useForm<MfaCodeInput, unknown, MfaCodeValues>({
    resolver: zodResolver(mfaCodeSchema),
    defaultValues: { code: "" },
  });

  const redirectTo = safeNextPath(searchParams.get("next")) ?? DEFAULT_AUTHED_ROUTE;

  const onSubmit = async (values: MfaCodeValues) => {
    setFormError(null);
    const result = await submitAuthForm("/api/auth/login/mfa", values, (field, message) => {
      if (field === "code") {
        form.setError("code", { message });
      }
    });

    if (!result.ok) {
      if (result.code === "mfa_challenge_expired") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Невірний код — помилка саме поля: виправляти треба його, а не форму.
      // Поле чистимо, бо наступний код усе одно інший: у TOTP той самий код
      // не приймається вдруге навіть у свої 30 секунд, а код відновлення
      // згорає після використання.
      if (result.code === "invalid_mfa_code") {
        form.setValue("code", "");
        form.setError("code", { message: result.message ?? "Невірний код" });
        return;
      }
      setFormError(result.message);
      return;
    }

    // `refresh()` скидає кеш роутера: до входу він міг закешувати редірект на /login.
    router.replace(redirectTo);
    router.refresh();
  };

  const toggleRecovery = () => {
    setRecovery((value) => !value);
    // Набране для іншого виду коду тут нічим не допоможе, а плутати буде.
    form.reset({ code: "" });
    setFormError(null);
  };

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="space-y-6">
        <div className="space-y-1 text-center">
          <h2 className="font-heading text-lg font-semibold">Підтвердіть, що це ви</h2>
          <p className="text-muted-foreground text-sm">
            {recovery
              ? "Введіть один із кодів відновлення, які ви зберегли під час підключення."
              : `Відкрийте застосунок-автентифікатор і введіть код для «${BRAND}».`}
          </p>
        </div>

        <FormAlert message={formError} />

        <FieldGroup>
          <TextField
            name="code"
            label={recovery ? "Код відновлення" : "Код із застосунку"}
            // `text`, а не `number`: код відновлення містить літери й дефіс, а
            // в числовому полі браузер ще й малює непотрібні стрілки.
            type="text"
            // `one-time-code` дає iOS і Android підказати код із застосунку
            // або SMS — на кодах відновлення це нічого не псує.
            autoComplete="one-time-code"
            // Для шести цифр цифрова клавіатура, для `XXXX-XXXX` — звичайна.
            inputMode={recovery ? "text" : "numeric"}
            autoFocus
            placeholder={recovery ? "XXXX-XXXX" : "123456"}
            description={
              recovery
                ? "Кожен код працює один раз. Використаний більше не підійде."
                : "Шість цифр. Код змінюється кожні 30 секунд."
            }
          />
        </FieldGroup>

        <Button type="submit" size="lg" className="w-full" disabled={form.formState.isSubmitting}>
          {form.formState.isSubmitting ? <Spinner aria-hidden /> : null}
          {form.formState.isSubmitting ? "Перевіряємо…" : "Підтвердити"}
        </Button>

        <div className="space-y-2 text-center text-sm">
          <Button type="button" variant="link" onClick={toggleRecovery} className="h-auto p-0">
            {recovery ? (
              <SmartphoneIcon aria-hidden data-icon="inline-start" />
            ) : (
              <KeyRoundIcon aria-hidden data-icon="inline-start" />
            )}
            {recovery ? "Ввести код із застосунку" : "Втратили доступ до застосунку?"}
          </Button>
          <p className="text-muted-foreground">
            {/* Посилання, а не кнопка «скасувати»: людині може знадобитися
                інший акаунт, і шлях назад має бути звичайною навігацією. */}
            <a
              href={LOGIN_ROUTE}
              className="text-foreground font-medium underline-offset-4 hover:underline"
            >
              Увійти іншим акаунтом
            </a>
          </p>
        </div>
      </form>
    </FormProvider>
  );
}
