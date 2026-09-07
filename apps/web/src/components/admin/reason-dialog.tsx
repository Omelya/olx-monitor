"use client";

import { TriangleAlertIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useState, useTransition, type ReactElement, type ReactNode } from "react";
import { toast } from "sonner";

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
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import { isReasonValid, type AdminMaybeDataResult } from "@/lib/admin/users-contract";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Діалог адмінської дії з полем причини.
 *
 * Один компонент на всі п'ять дій (блокування, розблокування, полиця, роль,
 * перегляд вмісту), бо в них однакова форма розмови: підтвердити намір,
 * пояснити навіщо, побачити відмову, якщо правило не дозволяє.
 *
 * ⚠️ **Успіх буває двох видів, і компонент розрізняє їх одним прапорцем.**
 * Чотири дії щось **міняють**: після них правильно закрити діалог і попросити
 * роутер перечитати сторінку — новий стан прийде з сервера. П'ята нічого не
 * міняє, а **повертає** чужий вміст, і `router.refresh()` після неї змив би з
 * екрана рівно те, заради чого її викликали (а повторний показ коштував би ще
 * одного рядка в журналі). Тому дія, яка щось повертає, передає `onSuccess` і
 * розпоряджається результатом сама.
 *
 * 🔴 **Причина — не формальність, і клієнт це підтверджує теж.** Для
 * блокування й видачі ролі бекенд відмовляє `422` на порожній причині
 * (`BlockRequest.reason`, `RoleAssignment.reason`). Кнопка тут блокується до
 * того, як людина щось напише, — не щоб «не турбувати сервер», а щоб вимога
 * була видна **до** натискання, а не після нього у вигляді помилки.
 *
 * 🔴 **Під полем написано, куди причина потрапляє.** Вона їде в
 * `admin_audit_log` у ту саму транзакцію, що й сама дія, і лишається там
 * назавжди — зокрема для самої людини, якої дія стосується. Той, хто пише
 * «спам», має знати, що це прочитають, а не вважати поле коментарем для себе.
 *
 * ⚠️ **Пробіли не вважаються причиною**: перевірка та сама, що на бекенді
 * (`_clean_reason()` у `app/services/admin_audit.py`), інакше рядок із самих
 * пробілів пройшов би кнопку й отримав 422.
 */
export function ReasonDialog<T = void>({
  trigger,
  title,
  description,
  confirmLabel,
  pendingLabel,
  successMessage,
  reasonRequired,
  reasonHint,
  destructive = false,
  extraFields,
  onConfirm,
  onSuccess,
}: {
  /**
   * Кнопка, що відкриває діалог.
   *
   * Саме `ReactElement`, а не `ReactNode`: `AlertDialogTrigger` приймає його в
   * `render` і **клонує**, додаючи власні обробники й `aria-*`. Текст або
   * `null` клонувати нема куди, тож тип звужений тут, а не з'ясовується в
   * рантаймі порожнім тригером.
   */
  trigger: ReactElement;
  title: string;
  /** Що станеться — своїми словами, до підтвердження. */
  description: ReactNode;
  confirmLabel: string;
  pendingLabel: string;
  successMessage: string;
  /** Чи вимагає бекенд непорожньої причини для цієї дії. */
  reasonRequired: boolean;
  /** Додаткове пояснення під полем причини — про наслідки саме цієї дії. */
  reasonHint?: ReactNode;
  destructive?: boolean;
  /** Поля, специфічні для дії (вибір полиці чи ролі). */
  extraFields?: ReactNode;
  onConfirm: (reason: string) => Promise<AdminMaybeDataResult<T>>;
  /**
   * Що зробити з результатом, якщо дія його повертає.
   *
   * Заданий `onSuccess` **скасовує** `router.refresh()`: див. докстрінг
   * компонента. Не заданий — поводимося як раніше, тобто як дія, що змінює
   * стан.
   */
  onSuccess?: (data: T) => void;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();
  const fieldId = useId();
  const hintId = `${fieldId}-hint`;

  const reasonOk = !reasonRequired || isReasonValid(reason);

  const confirm = () => {
    setError(null);
    setHint(null);
    startTransition(async () => {
      const result = await onConfirm(reason);
      if (!result.ok) {
        // Сесія скінчилася, поки діалог був відкритий, — тут уже нічого не
        // вдієш, окрім чесно відправити на вхід.
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        setError(result.message);
        setHint(result.hint);
        return;
      }
      setOpen(false);
      setReason("");
      toast.success(successMessage);
      if (onSuccess && result.data !== undefined) {
        // Дія повернула дані — показує їх викликач; перечитувати сторінку не
        // можна, це змило б їх з екрана.
        onSuccess(result.data);
        return;
      }
      // Картка й перелік перемальовуються серверним рендером: `revalidatePath`
      // у Server Action уже скинув їхній кеш, лишилося попросити роутер
      // перечитати сторінку.
      router.refresh();
    });
  };

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) {
          // Причина й помилка живуть рівно стільки, скільки відкритий діалог:
          // текст, написаний для одного акаунта, не має спливти в іншому.
          setReason("");
          setError(null);
          setHint(null);
        }
      }}
    >
      <AlertDialogTrigger render={trigger} />
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>

        <div className="flex flex-col gap-3">
          {/*
            ⚠️ Одна жива область на відмову **разом із поясненням**, а не
            `FormAlert` плюс абзац поруч. `FormAlert` несе власний
            `role="alert"`, тож при такому поділі скрінрідер прочитав би «собі
            роль не міняють» без єдиного, заради чого цей текст і написаний, —
            без причини, чому так і що робити далі. Вкладати `FormAlert`
            всередину другої області теж не можна: відмова озвучилася б двічі.
          */}
          {error ? (
            <div
              role="alert"
              className="border-destructive/30 bg-destructive/10 flex flex-col gap-1 rounded-lg border px-3 py-2"
            >
              <p className="text-destructive flex items-start gap-2 text-sm">
                <TriangleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
                <span>{error}</span>
              </p>
              {hint ? (
                <p className="text-muted-foreground pl-6 text-xs leading-relaxed">{hint}</p>
              ) : null}
            </div>
          ) : null}

          {extraFields}

          <div className="flex flex-col gap-1.5">
            <label htmlFor={fieldId} className="text-sm font-medium">
              Причина{reasonRequired ? "" : " (необов'язкова)"}
            </label>
            <Textarea
              id={fieldId}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              aria-describedby={hintId}
              aria-required={reasonRequired}
              rows={3}
              placeholder={
                reasonRequired ? "Наприклад: спам у зверненнях, звернення #1841" : "За потреби"
              }
            />
            <p id={hintId} className="text-muted-foreground text-xs leading-relaxed">
              Причина потрапляє в журнал адміністративних дій і лишається там назавжди — разом із
              тим, хто і коли це зробив. Її прочитає інша людина, зокрема та, якої дія стосується.
              {reasonHint ? <> {reasonHint}</> : null}
            </p>
          </div>
        </div>

        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>Скасувати</AlertDialogCancel>
          <AlertDialogAction
            variant={destructive ? "destructive" : "default"}
            // `AlertDialogAction` — це звичайна кнопка, а не `Close`
            // (див. `components/ui/alert-dialog.tsx`), тож діалог сам не
            // закривається. Саме це нам і треба: на відмові бекенда людина має
            // лишитися в діалозі з написаною причиною, а не побачити помилку в
            // тості над щойно зниклою формою.
            onClick={confirm}
            disabled={pending || !reasonOk}
          >
            {pending ? <Spinner aria-hidden /> : null}
            {pending ? pendingLabel : confirmLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
