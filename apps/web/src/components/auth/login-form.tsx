"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { RotateCcwIcon } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { Button } from "@/components/ui/button";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { ACCOUNT_RESTORE_WINDOW_DAYS } from "@/lib/account/restore-window";
import { MFA_REQUIRED_CODE } from "@/lib/auth/contract";
import { DEFAULT_AUTHED_ROUTE, MFA_ROUTE, REGISTER_ROUTE, safeNextPath } from "@/lib/routes";
import { loginSchema, type LoginInput, type LoginValues } from "@/lib/validation/auth";

import { submitAuthForm } from "./auth-submit";

/**
 * Форма входу — і те, чим вона стає для видаленого акаунта.
 *
 * Бекенд відповідає `account_deleted` **лише** після того, як пароль зійшовся
 * (див. `AuthService.authenticate`), тож у цьому стані ми точно знаємо, що
 * перед нами власник, і показуємо не помилку, а пропозицію повернути акаунт.
 * Інтонація тут навмисно спокійна: людина зробила все правильно, а те, що вона
 * бачить, — наслідок її ж рішення, а не збій. Червона врізка на цьому місці
 * читалася б як «щось зламалося».
 *
 * Відновлення — окремий крок, а не мовчазний наслідок входу: інакше видалення
 * скасовувалося б у того, хто просто ввів старі дані за звичкою.
 */
export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [formError, setFormError] = useState<string | null>(null);
  /** Текст бекенду з датою, до якої акаунт ще можна повернути. */
  const [restorable, setRestorable] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(false);

  const form = useForm<LoginInput, unknown, LoginValues>({
    resolver: zodResolver(loginSchema),
    defaultValues: { email: "", password: "" },
  });

  const reason = searchParams.get("reason");
  const redirectTo = safeNextPath(searchParams.get("next")) ?? DEFAULT_AUTHED_ROUTE;

  const enter = () => {
    // `refresh()` скидає кеш роутера: до входу він міг закешувати редірект на /login.
    router.replace(redirectTo);
    router.refresh();
  };

  const onSubmit = async (values: LoginValues) => {
    setFormError(null);
    setRestorable(null);
    const result = await submitAuthForm("/api/auth/login", values, (field, message) => {
      if (field === "email" || field === "password") {
        form.setError(field, { message });
      }
    });

    if (!result.ok) {
      // Пароль зійшовся, але сесії ще немає: акаунт під другим фактором.
      // Челендж уже лежить у власній куці (його поставив Route Handler), тож
      // тут лишається тільки довести людину до екрана коду — і донести туди
      // `?next=`, інакше після другого кроку вона потрапила б не туди, куди
      // йшла, а в застосунок «за замовчуванням».
      if (result.code === MFA_REQUIRED_CODE) {
        const next =
          redirectTo === DEFAULT_AUTHED_ROUTE ? "" : `?next=${encodeURIComponent(redirectTo)}`;
        router.push(`${MFA_ROUTE}${next}`);
        return;
      }
      // Акаунт видалено, але пароль вірний — пропонуємо повернути, а не сваримось.
      if (result.code === "account_deleted" && result.message) {
        setRestorable(result.message);
        return;
      }
      setFormError(result.message);
      return;
    }
    enter();
  };

  const restore = async () => {
    setRestoring(true);
    // Ті самі email і пароль, які бекенд щойно перевірив: другого введення тут
    // не просимо — воно нічого не додало б до вже доведеного.
    const result = await submitAuthForm("/api/auth/restore", form.getValues(), () => undefined);
    setRestoring(false);

    if (!result.ok) {
      setRestorable(null);
      setFormError(result.message);
      return;
    }
    enter();
  };

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate className="space-y-6">
        {reason === "expired" ? (
          <p role="status" className="bg-muted text-muted-foreground rounded-lg px-3 py-2 text-sm">
            Сесія завершилася. Увійдіть ще раз.
          </p>
        ) : null}

        {reason === "deleted" ? (
          <p role="status" className="bg-muted text-muted-foreground rounded-lg px-3 py-2 text-sm">
            Обліковий запис видалено. Передумали? Увійдіть протягом {ACCOUNT_RESTORE_WINDOW_DAYS}{" "}
            днів — і ми запропонуємо його повернути.
          </p>
        ) : null}

        <FormAlert message={formError} />

        {restorable ? (
          <div className="bg-muted text-muted-foreground space-y-3 rounded-lg px-3 py-3 text-sm">
            {/* `status`, а не `alert`: врізка з'являється після відправлення форми,
                і без живої області її поява лишилася б непоміченою для
                скрінрідера. Саме `status` (ввічливе оголошення), бо це не
                помилка — людина зробила все правильно. Кнопка навмисно поза
                оголошуваним текстом: озвучувати треба повідомлення, а не підпис
                елемента, до якого й так доведе таб. */}
            <p role="status" className="text-foreground">
              {restorable}
            </p>
            <p>Фільтри, канали й історія сповіщень повернуться такими, як були.</p>
            <Button type="button" onClick={restore} disabled={restoring} className="max-sm:w-full">
              {restoring ? (
                <Spinner aria-hidden />
              ) : (
                <RotateCcwIcon aria-hidden data-icon="inline-start" />
              )}
              {restoring ? "Відновлюємо…" : "Відновити акаунт"}
            </Button>
          </div>
        ) : null}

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
