"use client";

import { HeartIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useOptimistic, useState, useTransition } from "react";
import { toast } from "sonner";

import { ButtonLink } from "@/components/button-link";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Spinner } from "@/components/ui/spinner";
import { LOGIN_ROUTE, PLANS_ROUTE } from "@/lib/routes";
import { PLAN_CHANGE_NOTE } from "@/lib/plans/contract";
import { unwatchListingAction, watchListingAction } from "@/lib/watches/actions";
import { watchErrorCopy } from "@/lib/watches/errors";
import { isWatchLimitFailure, watchLimitCopy, type WatchLimitCopy } from "@/lib/watches/limit";
import { cn } from "@/lib/utils";

/**
 * Позначка «обране» на картці оголошення — і в стрічці фільтра, і в історії.
 *
 * ## Що вона робить насправді
 *
 * Обране в цьому сервісі — **не третя сутність**, а інший вигляд стеження.
 * Клік ставить оголошення на стеження (`POST /listings/{id}/watch`), повторний
 * клік — знімає. Людина при цьому не бачить слова «стеження» на самій картці:
 * їй показують серце, бо саме цим жестом вона й мислить. Але результат чесний
 * і повний — оголошення справді переїжджає в розділ «Стеження» з усіма
 * сповіщеннями, а не лягає в мертвий список закладок.
 *
 * ## Три відмови, і кожна лікується інакше
 *
 * * **Ліміт полиці** — не тост, а **діалог** (`watchLimitCopy`). Причина:
 *   тост зникає, а тут людині треба щось вирішити — звільнити слот або піти
 *   подивитися тарифи. Пропозиція ширшої полиці з'являється лише коли вона
 *   існує (`showPlans`); на `paid` її немає, бо там її немає й насправді.
 * * **Сесія скінчилася** — на `/login`, як усюди.
 * * **Решта** — тост зі словника кодів (`watchErrorCopy`), спільного з формою
 *   стеження: два діалекти для однієї відмови завели б два продукти.
 *
 * ## Зняття позначки питає підтвердження — і це не зайва обережність
 *
 * 🔴 Разом зі стеженням бекенд видаляє **його історію сповіщень** (FK
 * `ON DELETE CASCADE`). Для щойно доданого оголошення втрачати нічого, і
 * зайвий діалог там був би перешкодою на рівному місці; але картка в історії
 * сповіщень за визначенням має що втрачати. Тому підтвердження вмикається
 * прапорцем `confirmOnRemove` — його ставить той список, у якому зняття
 * справді щось забирає.
 *
 * ## Оптимістичний стан
 *
 * `useOptimistic` — той самий прийом, що в перемикачі стеження
 * (`watches/watch-card.tsx`): серце зафарбовується одразу, а якщо дія впала,
 * React сам відкочує стан разом із завершенням переходу. Без цього між кліком
 * і відповіддю сервера картка виглядала б так, ніби клік не зарахувався.
 */
export function FavoriteToggle({
  listingId,
  title,
  watchId,
  confirmOnRemove = false,
  className,
}: {
  listingId: number;
  /** Заголовок оголошення — тільки для доступних підписів і тексту діалогу. */
  title: string;
  /** Id стеження, якщо оголошення вже в обраному. `null` — ще ні. */
  watchId: number | null | undefined;
  /** Питати підтвердження перед зняттям — там, де разом зі стеженням зникає історія. */
  confirmOnRemove?: boolean;
  className?: string;
}) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  // ⚠️ **Підтверджений стан живе тут, а не тільки в пропсі.** Стрічка фільтра —
  // клієнтський компонент, який тримає свої рядки в `useState` і засіває їх
  // серверними даними **один раз** (`filters/listing-feed.tsx`): нескінченне
  // гортання інакше губило б підвантажені сторінки на кожному оновленні.
  // Через це `revalidatePath()` із серверної дії оновлює RSC-payload, але
  // `watch_id` у вже відмальованих сусідніх картках лишається старим — і три
  // поспіль позначені оголошення показували б зафарбованим лише останнє.
  // Тому кожна позначка після успішної відповіді сервера відповідає за себе
  // сама; проп лишається початковим значенням, а не єдиним джерелом правди.
  const [saved, setSaved] = useState(watchId != null);
  const [isFavorite, setOptimisticFavorite] = useOptimistic(saved);
  const [limit, setLimit] = useState<WatchLimitCopy | null>(null);
  const [confirming, setConfirming] = useState(false);

  const add = () => {
    startTransition(async () => {
      setOptimisticFavorite(true);
      const result = await watchListingAction(listingId);
      if (result.ok) {
        setSaved(true);
        toast.success("Додано в обране", {
          description: "Оголошення переїхало в «Стеження» — сповістимо про зміни.",
        });
        return;
      }
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Ліміт — єдина відмова, з якою людині треба щось вирішити, а не просто
      // прочитати. Тому діалог, який чекає, а не тост, який зникає.
      if (isWatchLimitFailure(result)) {
        setLimit(watchLimitCopy(result));
        return;
      }
      // `watch_already_exists` означає, що позначка вже стоїть — її поставили
      // в іншій вкладці. Стан тоді **лишається увімкненим**: відкотити його
      // означало б показати порожнє серце на оголошенні, яке в обраному є.
      if (result.code === "watch_already_exists") {
        setSaved(true);
      }
      const copy = watchErrorCopy(result);
      toast.error(copy.message, copy.hint ? { description: copy.hint } : undefined);
      router.refresh();
    });
  };

  const remove = () => {
    startTransition(async () => {
      setOptimisticFavorite(false);
      const result = await unwatchListingAction(listingId);
      if (result.ok) {
        setSaved(false);
        setConfirming(false);
        toast.success("Прибрано з обраного");
        return;
      }
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Стеження вже немає — його зняли деінде. Позначка має згаснути, а не
      // повернутися: сервер каже саме те, чого людина й домагалася.
      if (result.code === "watch_not_found") {
        setSaved(false);
        setConfirming(false);
      }
      const copy = watchErrorCopy(result);
      toast.error(copy.message, copy.hint ? { description: copy.hint } : undefined);
      router.refresh();
    });
  };

  const onClick = () => {
    if (!isFavorite) {
      add();
      return;
    }
    if (confirmOnRemove) {
      setConfirming(true);
      return;
    }
    remove();
  };

  const label = isFavorite ? `Прибрати «${title}» з обраного` : `Додати «${title}» в обране`;

  return (
    <>
      <button
        type="button"
        onClick={onClick}
        disabled={pending}
        aria-pressed={isFavorite}
        aria-label={label}
        title={label}
        data-favorite={isFavorite ? "on" : "off"}
        data-testid="favorite-toggle"
        className={cn(
          "focus-visible:ring-ring inline-flex size-9 shrink-0 items-center justify-center rounded-lg transition-colors focus-visible:ring-3 focus-visible:outline-none disabled:opacity-50",
          isFavorite
            ? "text-destructive hover:bg-destructive/10"
            : "text-muted-foreground hover:text-destructive hover:bg-muted",
          className,
        )}
      >
        {pending ? (
          <Spinner aria-hidden className="size-4" />
        ) : (
          // Заливка, а не друга іконка: «в обраному» і «не в обраному» мають
          // читатися як один елемент у двох станах, і різні контури зробили б
          // з них дві різні кнопки на одному місці.
          <HeartIcon aria-hidden className={cn("size-5", isFavorite && "fill-current")} />
        )}
      </button>

      <RemoveDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={title}
        pending={pending}
        onConfirm={remove}
      />
      <LimitDialog copy={limit} onClose={() => setLimit(null)} />
    </>
  );
}

/**
 * Підтвердження зняття з обраного — там, де воно забирає історію.
 *
 * Текст називає наслідок прямо («зникне історія сповіщень»), а не ховається за
 * «ви впевнені?»: питання без наслідку люди клацають не читаючи, і саме тому
 * воно нікого не рятує.
 */
function RemoveDialog({
  open,
  onOpenChange,
  title,
  pending,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  pending: boolean;
  onConfirm: () => void;
}) {
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Прибрати з обраного?</AlertDialogTitle>
          <AlertDialogDescription>
            «{title}» зникне зі «Стежень» разом з історією сповіщень про це оголошення. Скасувати це
            буде неможливо.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>Лишити</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={onConfirm} disabled={pending}>
            {pending ? <Spinner aria-hidden /> : null}
            {pending ? "Прибираємо…" : "Прибрати"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/**
 * «Досягнуто межі стежень» — і що з цим робити.
 *
 * Дві дороги, і друга з'являється лише коли справді існує (`copy.showPlans`).
 * 🔴 Кнопки «Оплатити» тут немає й бути не може: білінгу в сервісі немає,
 * полицю виставляє адміністратор — тому поруч із посиланням на тарифи стоїть
 * той самий чесний рядок, що й у налаштуваннях акаунта (`PLAN_CHANGE_NOTE`).
 * Обґрунтування — у `lib/watches/limit.ts` і `lib/plans/contract.ts`.
 */
function LimitDialog({ copy, onClose }: { copy: WatchLimitCopy | null; onClose: () => void }) {
  return (
    <AlertDialog open={copy !== null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{copy?.title ?? "Досягнуто межі стежень"}</AlertDialogTitle>
          <AlertDialogDescription>{copy?.message}</AlertDialogDescription>
        </AlertDialogHeader>

        <div className="text-muted-foreground space-y-3 text-sm">
          <p>{copy?.hint}</p>
          {copy?.upgrade ? (
            <div className="bg-muted/60 space-y-2 rounded-lg px-3 py-2">
              <p>{copy.upgrade}</p>
              <p className="text-xs">{PLAN_CHANGE_NOTE}</p>
            </div>
          ) : null}
        </div>

        <AlertDialogFooter>
          <AlertDialogCancel>Зрозуміло</AlertDialogCancel>
          {/*
            `ButtonLink`, а не `<AlertDialogAction render={<a/>}>`: Base UI у
            такій обгортці навішує на `<a>` роль `button`, і посилання
            перестає бути посиланням — зникає «відкрити в новій вкладці» й
            правильне озвучення скрінрідером. Тут це навігація на тарифи, тож
            роль має лишитися `link` (див. `components/button-link.tsx`).
          */}
          {copy?.showPlans ? <ButtonLink href={PLANS_ROUTE}>Подивитися тарифи</ButtonLink> : null}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
