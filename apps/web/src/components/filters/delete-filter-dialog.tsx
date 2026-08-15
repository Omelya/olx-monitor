"use client";

import { Trash2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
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
import { deleteFilterAction } from "@/lib/filters/actions";
import { FILTERS_ROUTE, LOGIN_ROUTE } from "@/lib/routes";

/**
 * Видалення з підтвердженням. Незворотне і забирає з собою історію збігів —
 * тому діалог, а не просто кнопка.
 */
export function DeleteFilterDialog({
  filterId,
  filterName,
  redirectAfterDelete = false,
  trigger,
}: {
  filterId: number;
  filterName: string;
  /** Зі сторінки редагування після видалення нема куди повертатись — ведемо до списку. */
  redirectAfterDelete?: boolean;
  /** Своя кнопка замість типової іконки-смітника. Саме елемент: Base UI клонує його через `render`. */
  trigger?: React.ReactElement;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [pending, startTransition] = useTransition();

  const confirmDelete = () => {
    startTransition(async () => {
      const result = await deleteFilterAction(filterId);
      if (!result.ok) {
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        toast.error(result.message);
        return;
      }
      setOpen(false);
      toast.success(`Фільтр «${filterName}» видалено`);
      if (redirectAfterDelete) {
        router.replace(FILTERS_ROUTE);
      }
    });
  };

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger
        render={
          trigger ?? (
            <Button
              variant="ghost"
              size="icon"
              className="text-muted-foreground hover:text-destructive"
              aria-label={`Видалити фільтр «${filterName}»`}
            >
              <Trash2Icon aria-hidden />
            </Button>
          )
        }
      />
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Видалити «{filterName}»?</AlertDialogTitle>
          <AlertDialogDescription>
            Фільтр зникне назавжди разом з історією його збігів. Скасувати це буде неможливо.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>Скасувати</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={confirmDelete} disabled={pending}>
            {pending ? <Spinner aria-hidden /> : null}
            {pending ? "Видаляємо…" : "Видалити"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
