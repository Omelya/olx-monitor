"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { MFA_REQUIRED_CODE } from "@/lib/auth/contract";
import { DEFAULT_AUTHED_ROUTE, LOGIN_ROUTE, MFA_ROUTE } from "@/lib/routes";
import {
  PASSWORD_MIN_LENGTH,
  registerSchema,
  type RegisterInput,
  type RegisterValues,
} from "@/lib/validation/auth";

import { submitAuthForm } from "./auth-submit";

const REGISTER_FIELDS = ["email", "password", "passwordConfirm"] as const;
type RegisterField = (typeof REGISTER_FIELDS)[number];

function isRegisterField(value: string): value is RegisterField {
  return (REGISTER_FIELDS as readonly string[]).includes(value);
}

export function RegisterForm() {
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<RegisterInput, unknown, RegisterValues>({
    resolver: zodResolver(registerSchema),
    defaultValues: { email: "", password: "", passwordConfirm: "" },
  });

  const onSubmit = async (values: RegisterValues) => {
    setFormError(null);
    const result = await submitAuthForm("/api/auth/register", values, (field, message) => {
      if (isRegisterField(field)) {
        form.setError(field, { message });
      }
    });

    if (!result.ok) {
      // Практично недосяжно (щойно створений акаунт 2FA не має), але гілка в
      // Route Handler-і є — і поводитися тут інакше, ніж на вході, означало б
      // мати два різні входи, з яких другий ніхто ніколи не перевіряв.
      if (result.code === MFA_REQUIRED_CODE) {
        router.push(MFA_ROUTE);
        return;
      }
      setFormError(result.message);
      return;
    }
    // Реєстрація одразу логінить — тому не на /login, а всередину застосунку.
    router.replace(DEFAULT_AUTHED_ROUTE);
    router.refresh();
  };

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="space-y-6">
        <FormAlert message={formError} />

        <FieldGroup>
          <TextField
            name="email"
            label="Email"
            type="email"
            inputMode="email"
            autoComplete="email"
            autoFocus
            placeholder="you@example.com"
          />
          <TextField
            name="password"
            label="Пароль"
            type="password"
            autoComplete="new-password"
            description={`Не коротший за ${PASSWORD_MIN_LENGTH} символів. Довга фраза надійніша за «Пароль1!».`}
          />
          <TextField
            name="passwordConfirm"
            label="Повторіть пароль"
            type="password"
            autoComplete="new-password"
          />
        </FieldGroup>

        <Button type="submit" size="lg" className="w-full" disabled={form.formState.isSubmitting}>
          {form.formState.isSubmitting ? <Spinner aria-hidden /> : null}
          {form.formState.isSubmitting ? "Створюємо акаунт…" : "Створити акаунт"}
        </Button>

        <p className="text-muted-foreground text-center text-sm">
          Уже є акаунт?{" "}
          <Link
            href={LOGIN_ROUTE}
            className="text-foreground font-medium underline-offset-4 hover:underline"
          >
            Увійти
          </Link>
        </p>
      </form>
    </FormProvider>
  );
}
