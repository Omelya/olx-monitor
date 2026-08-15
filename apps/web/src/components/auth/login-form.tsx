"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { DEFAULT_AUTHED_ROUTE, REGISTER_ROUTE, safeNextPath } from "@/lib/routes";
import { loginSchema, type LoginInput, type LoginValues } from "@/lib/validation/auth";

import { submitAuthForm } from "./auth-submit";

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [formError, setFormError] = useState<string | null>(null);

  const form = useForm<LoginInput, unknown, LoginValues>({
    resolver: zodResolver(loginSchema),
    defaultValues: { email: "", password: "" },
  });

  const sessionExpired = searchParams.get("reason") === "expired";
  const redirectTo = safeNextPath(searchParams.get("next")) ?? DEFAULT_AUTHED_ROUTE;

  const onSubmit = async (values: LoginValues) => {
    setFormError(null);
    const result = await submitAuthForm("/api/auth/login", values, (field, message) => {
      if (field === "email" || field === "password") {
        form.setError(field, { message });
      }
    });

    if (!result.ok) {
      setFormError(result.message);
      return;
    }
    // `refresh()` скидає кеш роутера: до входу він міг закешувати редірект на /login.
    router.replace(redirectTo);
    router.refresh();
  };

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="space-y-6">
        {sessionExpired ? (
          <p role="status" className="bg-muted text-muted-foreground rounded-lg px-3 py-2 text-sm">
            Сесія завершилася. Увійдіть ще раз.
          </p>
        ) : null}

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
            autoComplete="current-password"
          />
        </FieldGroup>

        <Button type="submit" size="lg" className="w-full" disabled={form.formState.isSubmitting}>
          {form.formState.isSubmitting ? <Spinner aria-hidden /> : null}
          {form.formState.isSubmitting ? "Входимо…" : "Увійти"}
        </Button>

        <p className="text-muted-foreground text-center text-sm">
          Ще немає акаунта?{" "}
          <Link
            href={REGISTER_ROUTE}
            className="text-foreground font-medium underline-offset-4 hover:underline"
          >
            Зареєструватися
          </Link>
        </p>
      </form>
    </FormProvider>
  );
}
