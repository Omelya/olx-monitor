"use client";

import { CheckCircle2Icon, MailIcon, TriangleAlertIcon } from "lucide-react";
import { useState, useTransition } from "react";

import { ButtonLink } from "@/components/button-link";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { confirmAccountEmailAction } from "@/lib/account/actions";
import { confirmEmailAction, unsubscribeEmailAction } from "@/lib/channels/actions";
import { CHANNELS_ROUTE, FILTERS_ROUTE } from "@/lib/routes";

/**
 * Сторінки за посиланнями з листа: підтвердження пошти акаунта, підтвердження
 * адреси сповіщень і відписка.
 *
 * Усі три — один компонент, бо в них однакова механіка й однакові стани: код
 * у посиланні, кнопка, один із трьох результатів. Розрізняються лише текстом і
 * тим, куди вести далі.
 *
 * **Чому кнопка, а не автоматична дія при відкритті.** Корпоративні поштові
 * фільтри й «захист від фішингу» переходять за кожним посиланням у листі, щоб
 * перевірити його. Якби перехід сам підтверджував адресу, підписку створював
 * би сканер замість людини — тобто підтвердження не підтверджувало б нічого, —
 * а одноразовий код відписки згорав би до того, як людина його натисне.
 * Тому GET нічого не змінює, а дію виконує POST із цієї кнопки.
 */

type Mode = "verify" | "confirm" | "unsubscribe";

/** Що показати після успіху: текст і куди вести далі. */
interface Outcome {
  email: string | null;
  /** Лише для `verify`: разом з акаунтом увімкнувся й канал пошти. */
  channelConnected?: boolean;
}

const COPY = {
  verify: {
    title: "Підтвердьте пошту акаунта",
    hint: "Натисніть кнопку — і зможете створювати фільтри й підключати сповіщення.",
    action: "Підтвердити пошту",
    pending: "Підтверджуємо…",
    missing: "У посиланні немає коду підтвердження. Відкрийте лист і натисніть посилання ще раз.",
    next: { href: FILTERS_ROUTE, label: "До моїх фільтрів" },
    done: ({ email, channelConnected }: Outcome) => {
      const head = email ? `Готово: ${email} підтверджено.` : "Готово: пошту підтверджено.";
      return channelConnected
        ? `${head} Сповіщення приходитимуть на цю адресу.`
        : `${head} Тепер можна створювати фільтри й підключати сповіщення.`;
    },
  },
  confirm: {
    title: "Підтвердьте адресу",
    hint: "Натисніть кнопку — і сповіщення про нові оголошення почнуть приходити на цю адресу.",
    action: "Підтвердити адресу",
    pending: "Підтверджуємо…",
    missing: "У посиланні немає коду підтвердження. Відкрийте лист і натисніть посилання ще раз.",
    next: { href: CHANNELS_ROUTE, label: "До налаштувань сповіщень" },
    done: ({ email }: Outcome) =>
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
    next: { href: CHANNELS_ROUTE, label: "До налаштувань сповіщень" },
    done: ({ email }: Outcome) =>
      email
        ? `Готово: листи на ${email} більше не надсилаються.`
        : "Готово: листи на цю адресу більше не надсилаються.",
  },
} as const;

async function run(mode: Mode, token: string): Promise<Outcome | { message: string }> {
  if (mode === "verify") {
    const result = await confirmAccountEmailAction(token);
    return result.ok
      ? { email: result.email, channelConnected: result.channelConnected }
      : { message: result.message };
  }
  const result =
    mode === "confirm" ? await confirmEmailAction(token) : await unsubscribeEmailAction(token);
  return result.ok ? { email: result.email } : { message: result.message };
}

export function EmailTokenPanel({ mode, token }: { mode: Mode; token: string | null }) {
  const copy = COPY[mode];
  const [pending, start] = useTransition();
  const [done, setDone] = useState<Outcome | null>(null);
  const [error, setError] = useState<string | null>(null);

  const submit = () => {
    if (!token) {
      return;
    }
    start(async () => {
      setError(null);
      const outcome = await run(mode, token);
      if ("message" in outcome) {
        setError(outcome.message);
        return;
      }
      setDone(outcome);
    });
  };

  if (done !== null) {
    return (
      <Panel icon={<CheckCircle2Icon aria-hidden className="size-8 text-emerald-600" />}>
        <p role="status" className="text-sm break-words">
          {copy.done(done)}
        </p>
        {/* `ButtonLink`, а не `<Button render={<Link/>}>`: у другому варіанті Base
            UI навішує на `<a>` роль `button` і посилання перестає бути
            посиланням — див. `components/button-link.tsx`. */}
        <ButtonLink href={copy.next.href} size="lg" className="w-full">
          {copy.next.label}
        </ButtonLink>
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
