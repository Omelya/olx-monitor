"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import {
  CheckCircle2Icon,
  RefreshCwIcon,
  ShieldCheckIcon,
  ShieldOffIcon,
  ShieldPlusIcon,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { FormProvider, useForm } from "react-hook-form";

import { QrCode } from "@/components/account/qr-code";
import { RecoveryCodes } from "@/components/account/recovery-codes";
import { FormAlert } from "@/components/form-alert";
import { TextField } from "@/components/form/text-field";
import { InfoNote } from "@/components/info-note";
import { RelativeTime } from "@/components/relative-time";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Field, FieldError, FieldLabel } from "@/components/ui/field";
import { FieldGroup } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import {
  confirmMfaAction,
  disableMfaAction,
  regenerateRecoveryCodesAction,
  startMfaSetupAction,
} from "@/lib/account/mfa-actions";
import type { MfaSetup, MfaStatus } from "@/lib/account/mfa-contract";
import { LOGIN_ROUTE } from "@/lib/routes";
import { mfaCodeSchema, type MfaCodeInput, type MfaCodeValues } from "@/lib/validation/mfa";

/**
 * Розділ «Двофакторна автентифікація» на сторінці налаштувань.
 *
 * Компонент веде людину трьома станами, і кожен з них — окремий екран, а не
 * форма з умовними полями: **вимкнено** (кнопка «Підключити»), **підключення**
 * (QR плюс секрет плюс поле коду) і **увімкнено** (скільки кодів лишилося,
 * новий список, вимкнення).
 *
 * 🔴 **Стан приходить із сервера пропсом, а не читається тут при монтуванні.**
 * Сторінка налаштувань і так `force-dynamic`, тобто свіжа на кожне відкриття,
 * і зайвий запит із браузера лише додав би мить, коли розділ показує «нічого».
 * Після кожної дії, яка міняє стан, Server Action робить `revalidatePath`, а
 * компонент — `router.refresh()`.
 *
 * 🔴 **Секрет не запитується наперед.** `POST /me/mfa/setup` **перегенерує**
 * секрет на кожен виклик, тобто «підвантажити QR про всяк випадок» означало б
 * ламати той, який людина щойно відсканувала. Тому секрет з'являється рівно
 * тоді, коли натиснули «Підключити», і живе в стані компонента — на сервер за
 * ним більше не ходять ніколи.
 */
export function TwoFactor({ status, email }: { status: MfaStatus; email?: string }) {
  const router = useRouter();
  const [setup, setSetup] = useState<MfaSetup | null>(null);
  /** Коди відновлення — рівно доти, доки людина не закрила екран. */
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, start] = useTransition();

  const form = useForm<MfaCodeInput, unknown, MfaCodeValues>({
    resolver: zodResolver(mfaCodeSchema),
    defaultValues: { code: "" },
  });

  /** Сесія скінчилася до того, як ми дійшли до бекенду — сказати можна лише на вході. */
  const bounceIfSignedOut = (code: string): boolean => {
    if (code === "unauthorized") {
      router.replace(`${LOGIN_ROUTE}?reason=expired`);
      return true;
    }
    return false;
  };

  const beginSetup = () => {
    start(async () => {
      setError(null);
      const result = await startMfaSetupAction();
      if (!result.ok) {
        if (bounceIfSignedOut(result.code)) {
          return;
        }
        setError(result.message);
        return;
      }
      setSetup(result.setup);
      form.reset({ code: "" });
    });
  };

  const confirm = async (values: MfaCodeValues) => {
    setError(null);
    const result = await confirmMfaAction(values.code);
    if (!result.ok) {
      if (bounceIfSignedOut(result.code)) {
        return;
      }
      if (result.field === "code") {
        // Код одноразовий і вже витрачений — наступний усе одно інший.
        form.setValue("code", "");
        form.setError("code", { message: result.message });
        return;
      }
      setError(result.message);
      return;
    }
    // Секрет більше не потрібен: 2FA увімкнена, і показувати його далі
    // означало б тримати таємницю на екрані без потреби.
    setSetup(null);
    setCodes(result.codes);
    router.refresh();
  };

  const regenerate = () => {
    start(async () => {
      setError(null);
      const result = await regenerateRecoveryCodesAction();
      if (!result.ok) {
        if (bounceIfSignedOut(result.code)) {
          return;
        }
        setError(result.message);
        return;
      }
      setCodes(result.codes);
      router.refresh();
    });
  };

  // ── Екран кодів: перекриває решту, поки людина їх не сховала ──────────
  //
  // Саме перекриває, а не показується під розділом: це єдина мить, коли коди
  // існують, і будь-що поруч (кнопка «вимкнути», лічильник) відволікало б від
  // єдиної дії, яка тут має значення, — зберегти їх.
  if (codes) {
    return (
      <div className="space-y-4">
        <RecoveryCodes codes={codes} email={email} />
        <Button type="button" variant="outline" onClick={() => setCodes(null)}>
          Я зберіг коди
        </Button>
      </div>
    );
  }

  // ── Екран підключення: QR, секрет і поле коду ─────────────────────────
  if (setup) {
    return (
      <FormProvider {...form}>
        <form onSubmit={form.handleSubmit(confirm)} noValidate className="space-y-4">
          <FormAlert message={error} />

          <ol className="text-muted-foreground list-decimal space-y-1 pl-5 text-sm">
            <li>Відкрийте застосунок-автентифікатор (Google Authenticator, 1Password, Aegis…).</li>
            <li>Відскануйте QR-код або введіть секрет вручну.</li>
            <li>Введіть шестизначний код, який покаже застосунок.</li>
          </ol>

          <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center">
            {/* Рамка світла завжди — QR читається за контрастом, і в темній
                темі темні модулі на темному тлі камера не бачить. */}
            <div className="rounded-lg border bg-white p-2">
              <QrCode value={setup.provisioningUri} className="size-40" />
            </div>

            <div className="min-w-0 space-y-1">
              <p className="text-sm font-medium">Не працює камера?</p>
              <p className="text-muted-foreground text-sm">Введіть цей секрет у застосунок:</p>
              {/* `select-all` — щоб секрет виділявся одним кліком: його
                  переписують вручну, і промах по межі рядка тут коштує
                  непрацюючого коду. */}
              <code className="bg-muted block rounded px-2 py-1 font-mono text-sm break-all select-all">
                {setup.secret}
              </code>
            </div>
          </div>

          <FieldGroup>
            <TextField
              name="code"
              label="Код із застосунку"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              description="Шість цифр. Код змінюється кожні 30 секунд."
            />
          </FieldGroup>

          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={form.formState.isSubmitting}>
              {form.formState.isSubmitting ? (
                <Spinner aria-hidden />
              ) : (
                <ShieldCheckIcon aria-hidden data-icon="inline-start" />
              )}
              {form.formState.isSubmitting ? "Перевіряємо…" : "Підтвердити й увімкнути"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                // Секрет просто забуваємо. Гасити його на бекенді не треба:
                // непідтверджений секрет 2FA не вмикає, а наступне
                // «Підключити» видасть новий і перезапише цей.
                setSetup(null);
                setError(null);
              }}
              disabled={form.formState.isSubmitting}
            >
              Скасувати
            </Button>
          </div>

          <InfoNote>
            Поки код не підтверджено, вхід працює як раніше — 2FA ще не увімкнена. Якщо закриєте цю
            сторінку, підключення доведеться почати спочатку з новим QR-кодом.
          </InfoNote>
        </form>
      </FormProvider>
    );
  }

  // ── Екран «увімкнено» ─────────────────────────────────────────────────
  if (status.enabled) {
    return (
      <div className="space-y-4">
        <FormAlert message={error} />

        <p className="flex items-start gap-2 text-sm">
          <CheckCircle2Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-emerald-600" />
          <span>
            Увімкнено{" "}
            {status.confirmedAt ? (
              <>
                <RelativeTime iso={status.confirmedAt} />.{" "}
              </>
            ) : null}
            При вході ми проситимемо код із застосунку.
          </span>
        </p>

        <div className="text-sm">
          <p>
            Кодів відновлення лишилося:{" "}
            <b className={status.recoveryCodesLeft === 0 ? "text-destructive" : undefined}>
              {status.recoveryCodesLeft}
            </b>
          </p>
          {status.recoveryCodesLeft <= 2 ? (
            <p className="text-muted-foreground mt-1">
              {status.recoveryCodesLeft === 0
                ? "Кодів не лишилося: без застосунку ви не увійдете. Згенеруйте новий список."
                : "Кодів майже не лишилося — саме час згенерувати новий список."}
            </p>
          ) : null}
        </div>

        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={regenerate} disabled={pending}>
            {pending ? (
              <Spinner aria-hidden />
            ) : (
              <RefreshCwIcon aria-hidden data-icon="inline-start" />
            )}
            Нові коди відновлення
          </Button>
          <DisableDialog onDone={() => router.refresh()} onSignedOut={bounceIfSignedOut} />
        </div>

        <InfoNote>
          Новий список кодів гасить попередній цілком — старий аркуш перестане працювати.
        </InfoNote>
      </div>
    );
  }

  // ── Екран «вимкнено» ──────────────────────────────────────────────────
  return (
    <div className="space-y-4">
      <FormAlert message={error} />

      <p className="text-muted-foreground text-sm">
        Другий фактор — це шестизначний код із застосунку на телефоні. Навіть якщо пароль хтось
        дізнається, без телефона він не увійде.
        {status.setupStarted ? " Ви вже починали підключення — воно не завершене." : ""}
      </p>

      <Button type="button" onClick={beginSetup} disabled={pending} className="max-sm:w-full">
        {pending ? (
          <Spinner aria-hidden />
        ) : (
          <ShieldPlusIcon aria-hidden data-icon="inline-start" />
        )}
        {status.setupStarted ? "Продовжити підключення" : "Підключити"}
      </Button>
    </div>
  );
}

/**
 * Вимкнення 2FA — у діалозі й із паролем.
 *
 * Пароль питається в діалозі, а не в самій секції, рівно з тієї ж причини, що
 * й у видаленні акаунта: інпут, який просто стоїть на сторінці, виглядає як
 * форма, у якій щось треба заповнити «просто так». У діалозі він стоїть поруч
 * із поясненням наслідків.
 *
 * 🔴 **Відмову адміністраторові показуємо словами, а не кодом помилки.**
 * Бекенд відповідає `403 mfa_required_for_admin`, і його текст правильний, але
 * людині потрібен ще й вихід: спершу зняти з себе роль. Голий рядок помилки
 * читався б як «щось зламалося», хоч насправді все працює як задумано.
 */
function DisableDialog({
  onDone,
  onSignedOut,
}: {
  onDone: () => void;
  onSignedOut: (code: string) => boolean;
}) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [adminRefusal, setAdminRefusal] = useState(false);
  const [pending, startTransition] = useTransition();

  const confirmDisable = () => {
    if (!password) {
      setError("Введіть поточний пароль");
      return;
    }
    startTransition(async () => {
      setError(null);
      setAdminRefusal(false);
      const result = await disableMfaAction(password);
      if (!result.ok) {
        if (onSignedOut(result.code)) {
          return;
        }
        if (result.code === "mfa_required_for_admin") {
          setAdminRefusal(true);
          return;
        }
        setError(result.message);
        return;
      }
      setOpen(false);
      setPassword("");
      onDone();
    });
  };

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        // Закрили — забуваємо і пароль, і помилку: наступного разу діалог має
        // бути чистим, а не з залишеним у DOM секретом.
        if (!next) {
          setPassword("");
          setError(null);
          setAdminRefusal(false);
        }
      }}
    >
      <AlertDialogTrigger
        render={
          <Button variant="outline">
            <ShieldOffIcon aria-hidden data-icon="inline-start" />
            Вимкнути 2FA
          </Button>
        }
      />
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Вимкнути двофакторну автентифікацію?</AlertDialogTitle>
          <AlertDialogDescription>
            Секрет і всі коди відновлення буде видалено. Вхід знову проситиме лише пароль, а
            наступне підключення почнеться з нуля й нового QR-коду.
          </AlertDialogDescription>
        </AlertDialogHeader>

        {adminRefusal ? (
          <p
            role="alert"
            className="border-destructive/30 bg-destructive/10 text-destructive rounded-lg border px-3 py-2 text-sm"
          >
            Для адміністраторів двофакторна автентифікація обов&apos;язкова, тому вимкнути її не
            можна. Якщо вона вам справді не потрібна — спершу складіть із себе адміністративну роль
            (або попросіть про це іншого суперадміна), і тоді вимкнення спрацює.
          </p>
        ) : (
          <Field data-invalid={error ? true : undefined}>
            {/* Підпис відрізняється від «Поточний пароль» у формі зміни пароля
                навмисно. Обидва поля живуть на одній сторінці (діалог Base UI
                малюється порталом у `<body>`, тобто поза секцією), і два
                однакові підписи означають, що ні скрінрідер, ні тест не
                бачать різниці між «змінюю пароль» і «вимикаю 2FA». Заразом
                підпис називає, за що саме людина зараз платить паролем. */}
            <FieldLabel htmlFor="disable-mfa-password">Пароль для вимкнення 2FA</FieldLabel>
            <Input
              id="disable-mfa-password"
              type="password"
              autoComplete="current-password"
              className="h-10 md:h-9"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "disable-mfa-password-error" : undefined}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={pending}
            />
            <FieldError id="disable-mfa-password-error">{error}</FieldError>
          </Field>
        )}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>
            {adminRefusal ? "Зрозуміло" : "Скасувати"}
          </AlertDialogCancel>
          {adminRefusal ? null : (
            <AlertDialogAction variant="destructive" onClick={confirmDisable} disabled={pending}>
              {pending ? <Spinner aria-hidden /> : null}
              {pending ? "Вимикаємо…" : "Так, вимкнути"}
            </AlertDialogAction>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
