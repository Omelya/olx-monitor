"use client";

import { useRouter } from "next/navigation";
import { useOptimistic, useTransition } from "react";
import { toast } from "sonner";

import { Switch } from "@/components/ui/switch";
import { setSourceEnabledAction } from "@/lib/admin/sources-actions";
import type { SourceToggle } from "@/lib/api/types";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Перемикач одного джерела збору.
 *
 * Форма — та сама, що в `filter-card.tsx`: `useOptimistic` + `useTransition`,
 * тобто тумблер рухається одразу, а справжнє значення приїжджає з
 * `revalidatePath`. Діалогу з причиною тут навмисно немає, на відміну від дій
 * над акаунтом: причина для цієї дії необов'язкова, а зайвий крок між наміром
 * «вимкнути зламане джерело» і самим вимкненням — це секунди в той момент,
 * коли їх найменше.
 *
 * ⚠️ **Успіх показується тостом, а не мовчанням** — і це відхилення від
 * `filter-card.tsx`, де успіх тихий. Там результат видно на тій самій картці
 * (фільтр збляк), тут же зміна стосується всього сервісу, а на екрані
 * рухається лише сам тумблер. Підтвердження словами каже, що зміна доїхала до
 * сервера, а не лише до браузера.
 */
export function SourceSwitch({
  source,
  disabled,
  disabledHint,
}: {
  source: SourceToggle;
  /** Немає права перемикати (модератор) — тумблер видно, але він не працює. */
  disabled?: boolean;
  /** Чому саме не працює — іде в `title`, бо інакше про це ніде не дізнатись. */
  disabledHint?: string;
}) {
  const router = useRouter();
  const [enabled, setOptimisticEnabled] = useOptimistic(source.enabled);
  const [pending, startTransition] = useTransition();

  const toggle = (next: boolean) => {
    startTransition(async () => {
      setOptimisticEnabled(next);
      const result = await setSourceEnabledAction(source.key, next);
      if (result.ok) {
        toast.success(
          next
            ? `Збір з ${source.label} увімкнено`
            : `Збір з ${source.label} вимкнено. Уже зібрані оголошення лишаються на місці`,
        );
        return;
      }
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      toast.error(result.message);
    });
  };

  return (
    <Switch
      checked={enabled}
      onCheckedChange={toggle}
      disabled={disabled || pending}
      title={disabled ? disabledHint : undefined}
      aria-label={`Збирати оголошення з ${source.label}`}
    />
  );
}
