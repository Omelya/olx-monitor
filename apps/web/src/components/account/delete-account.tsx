"use client";

import { Trash2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";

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
import { Input } from "@/components/ui/input";
import { Spinner } from "@/components/ui/spinner";
import { deleteAccountAction } from "@/lib/account/actions";
import { ACCOUNT_RESTORE_WINDOW_DAYS } from "@/lib/account/restore-window";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Видалення облікового запису — остання секція налаштувань.
 *
 * Чотири речі, які тут вирішені навмисно.
 *
 * **Пароль питаємо в діалозі, а не на сторінці.** Бекенд вимагає його з тієї ж
 * причини, що й на зміні пароля (викрадений токен не має зносити акаунт), а
 * інпут, який стоїть просто в секції, виглядає як форма, у якій щось треба
 * заповнити «просто так». У діалозі він стоїть поруч із поясненням наслідків —
 * тобто в тому єдиному місці, де людина вже знає, за що платить.
 *
 * **Строк називаємо словами, і не лише «14 днів».** «Видалити назавжди» тут
 * було б неправдою, а «видалити» без пояснення — недомовкою: рівно два тижні
 * акаунт можна повернути входом, а після них зникає все. Обидві половини
 * сказані до натискання, а не після.
 *
 * Підпис кнопки в діалозі інший за підпис тригера («Так, видалити» проти
 * «Видалити акаунт») — і не заради стилістики: два однакові підписи на одному
 * екрані означають, що ні людина, ні тест не бачать різниці між «відкрити
 * діалог» і «виконати».
 *
 * **Після успіху йдемо на `/login?reason=deleted`.** Куки стирає сама Server
 * Action (токени вже мертві), тож лишатися на сторінці не можна: вона
 * перемалювалася б у «сесія завершилася» — тобто в помилку замість
 * підтвердження, що все спрацювало.
 */
export function DeleteAccount() {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const confirmDelete = () => {
    if (!password) {
      setError("Введіть поточний пароль");
      return;
    }
    startTransition(async () => {
      setError(null);
      const result = await deleteAccountAction(password);
      if (!result.ok) {
        // Сесія скінчилася до того, як ми дійшли до бекенду: акаунт на місці,
        // а сказати про це можна лише на формі входу.
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        setError(result.message);
        return;
      }
      setOpen(false);
      router.replace(`${LOGIN_ROUTE}?reason=deleted`);
    });
  };

  return (
    <div className="space-y-3">
      <p className="text-muted-foreground text-sm">
        Фільтри, підключені канали й історія сповіщень зникнуть разом з акаунтом. Перші{" "}
        <b className="text-foreground">{ACCOUNT_RESTORE_WINDOW_DAYS} днів</b> усе це ще можна
        повернути — просто увійдіть тими самими email і паролем. Після цього строку дані видаляються
        назавжди.
      </p>

      <AlertDialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          // Закрили діалог — забуваємо і пароль, і помилку: наступного разу
          // людина має побачити чистий діалог, а не залишений у DOM секрет.
          if (!next) {
            setPassword("");
            setError(null);
          }
        }}
      >
        <AlertDialogTrigger
          render={
            <Button variant="destructive" size="lg" className="max-sm:w-full">
              <Trash2Icon aria-hidden data-icon="inline-start" />
              Видалити акаунт
            </Button>
          }
        />
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Видалити обліковий запис?</AlertDialogTitle>
            <AlertDialogDescription>
              Акаунт перестане працювати одразу: вхід, фільтри й сповіщення. Передумаєте — увійдіть
              протягом {ACCOUNT_RESTORE_WINDOW_DAYS} днів, і все повернеться таким, як було. Через{" "}
              {ACCOUNT_RESTORE_WINDOW_DAYS} днів дані буде видалено назавжди, і відновити їх стане
              неможливо.
            </AlertDialogDescription>
          </AlertDialogHeader>

          <Field data-invalid={error ? true : undefined}>
            <FieldLabel htmlFor="delete-account-password">Поточний пароль</FieldLabel>
            <Input
              id="delete-account-password"
              type="password"
              autoComplete="current-password"
              className="h-10 md:h-9"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "delete-account-password-error" : undefined}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={pending}
            />
            <FieldError id="delete-account-password-error">{error}</FieldError>
          </Field>

          <AlertDialogFooter>
            <AlertDialogCancel disabled={pending}>Скасувати</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={confirmDelete} disabled={pending}>
              {pending ? <Spinner aria-hidden /> : null}
              {pending ? "Видаляємо…" : "Так, видалити"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
