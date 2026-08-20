"use client";

import { CheckCircle2Icon, MailIcon, ShieldAlertIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import { RelativeTime } from "@/components/relative-time";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { sendEmailVerificationAction } from "@/lib/account/actions";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Стан підтвердження пошти акаунта й кнопка «Надіслати ще раз».
 *
 * Головне тут — сказати, **що саме не працює без підтвердження**, і зробити це
 * приглушено. Людина, яка щойно зареєструвалася, ще нічого не зробила не так;
 * червона помилка на сторінці налаштувань виглядала б як поломка акаунта.
 *
 * У підтвердженого кнопки немає навмисно: другий лист на підтверджену адресу
 * бекенд віддає `409`, і кнопка, яка гарантовано впирається в помилку, гірша за
 * її відсутність. Лишається сам факт і коли це сталося.
 */
export function EmailVerification({
  email,
  verifiedAt,
}: {
  email: string | undefined;
  verifiedAt: string | null;
}) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (verifiedAt) {
    return (
      <p className="flex items-start gap-2 text-sm">
        <CheckCircle2Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-emerald-600" />
        <span>
          Пошту підтверджено <RelativeTime iso={verifiedAt} />. Усі дії в кабінеті доступні.
        </span>
      </p>
    );
  }

  const send = () => {
    start(async () => {
      setError(null);
      const result = await sendEmailVerificationAction();
      if (!result.ok) {
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        setError(result.message);
        return;
      }
      setSentTo(result.email);
    });
  };

  return (
    <div className="space-y-3">
      <p className="bg-muted/60 text-muted-foreground flex items-start gap-2 rounded-lg px-3 py-2 text-sm leading-relaxed">
        <ShieldAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
        <span>
          Пошту <b className="text-foreground break-all">{email ?? "акаунта"}</b> ще не
          підтверджено. Поки що не можна створювати фільтри й підключати сповіщення — усе інше
          працює як завжди. Посилання ми надіслали при реєстрації; якщо листа немає, перевірте теку
          «Спам» або замовте новий.
        </span>
      </p>

      {sentTo ? (
        <p role="status" className="text-sm">
          Лист із посиланням надіслано на <b className="break-all">{sentTo}</b>. Перейдіть за
          посиланням — і обмеження зникне. Немає листа? Перевірте теку «Спам».
        </p>
      ) : null}

      {error ? (
        <p
          role="alert"
          className="border-destructive/30 bg-destructive/10 text-destructive rounded-lg border px-3 py-2 text-sm"
        >
          {error}
        </p>
      ) : null}

      <Button onClick={send} disabled={pending} size="lg" className="max-sm:w-full">
        {pending ? <Spinner aria-hidden /> : <MailIcon aria-hidden data-icon="inline-start" />}
        {pending ? "Надсилаємо…" : "Надіслати ще раз"}
      </Button>
    </div>
  );
}
