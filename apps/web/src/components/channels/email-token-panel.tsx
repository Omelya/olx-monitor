"use client";

import { CheckCircle2Icon, MailIcon, TriangleAlertIcon } from "lucide-react";
import Link from "next/link";
import { useState, useTransition } from "react";

import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { confirmEmailAction, unsubscribeEmailAction } from "@/lib/channels/actions";
import { CHANNELS_ROUTE } from "@/lib/routes";

/**
 * Сторінки за посиланнями з листа: підтвердження адреси й відписка.
 *
 * **Чому кнопка, а не автоматична дія при відкритті.** Корпоративні поштові
 * фільтри й «захист від фішингу» переходять за кожним посиланням у листі, щоб
 * перевірити його. Якби перехід сам підтверджував адресу, підписку створював
 * би сканер замість людини — тобто підтвердження не підтверджувало б нічого, —
 * а одноразовий код відписки згорав би до того, як людина його натисне.
 * Тому GET нічого не змінює, а дію виконує POST із цієї кнопки.
 */

type Mode = "confirm" | "unsubscribe";

const COPY = {
  confirm: {
    title: "Підтвердьте адресу",
    hint: "Натисніть кнопку — і сповіщення про нові оголошення почнуть приходити на цю адресу.",
    action: "Підтвердити адресу",
    pending: "Підтверджуємо…",
    missing: "У посиланні немає коду підтвердження. Відкрийте лист і натисніть посилання ще раз.",
    done: (email: string | null) =>
      email
        ? `Готово: ${email} підтверджено. Сповіщення приходитимуть сюди.`
        : "Готово: адресу підтверджено.",
  },
  unsubscribe: {
    title: "Відписатися від листів",
    hint: "Ми від'єднаємо пошту від сповіщень і забудемо адресу. Фільтри й акаунт лишаться на місці.",
    action: "Відписатися",
    pending: "Відписуємо…",
    missing: "У посиланні немає коду. Відкрийте лист і натисніть посилання ще раз.",
    done: (email: string | null) =>
      email
        ? `Готово: листи на ${email} більше не надсилаються.`
        : "Готово: листи на цю адресу більше не надсилаються.",
  },
} as const;

export function EmailTokenPanel({ mode, token }: { mode: Mode; token: string | null }) {
  const copy = COPY[mode];
  const [pending, start] = useTransition();
  const [done, setDone] = useState<string | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  const submit = () => {
    if (!token) {
      return;
    }
    start(async () => {
      setError(null);
      const result =
        mode === "confirm" ? await confirmEmailAction(token) : await unsubscribeEmailAction(token);
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setDone(result.email);
    });
  };

  if (done !== undefined) {
    return (
      <Panel icon={<CheckCircle2Icon aria-hidden className="size-8 text-emerald-600" />}>
        <p role="status" className="text-sm break-words">
          {copy.done(done)}
        </p>
        <Button render={<Link href={CHANNELS_ROUTE} />} size="lg" className="w-full">
          До налаштувань сповіщень
        </Button>
      </Panel>
    );
  }

  if (!token) {
    return (
      <Panel icon={<TriangleAlertIcon aria-hidden className="text-destructive size-8" />}>
        <p role="alert" className="text-sm">
          {copy.missing}
        </p>
      </Panel>
    );
  }

  return (
    <Panel icon={<MailIcon aria-hidden className="text-primary size-8" />}>
      <div className="space-y-1">
        <h2 className="font-heading text-lg font-medium">{copy.title}</h2>
        <p className="text-muted-foreground text-sm">{copy.hint}</p>
      </div>
      {error ? (
        <p
          role="alert"
          className="border-destructive/30 bg-destructive/10 text-destructive w-full rounded-lg border px-3 py-2 text-sm"
        >
          {error}
        </p>
      ) : null}
      <Button onClick={submit} disabled={pending} size="lg" className="w-full">
        {pending ? <Spinner aria-hidden /> : null}
        {pending ? copy.pending : copy.action}
      </Button>
    </Panel>
  );
}

function Panel({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="bg-card flex flex-col items-center gap-4 rounded-xl border p-6 text-center">
      {icon}
      {children}
    </div>
  );
}
