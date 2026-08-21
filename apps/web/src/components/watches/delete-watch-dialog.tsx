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
import { LOGIN_ROUTE } from "@/lib/routes";
import { deleteWatchAction } from "@/lib/watches/actions";
import { watchErrorCopy } from "@/lib/watches/errors";

/**
 * Видалення стеження з підтвердженням — за зразком `delete-filter-dialog.tsx`.
 *
 * Діалог, а не проста кнопка, з тієї ж причини: дія незворотна й забирає з
 * собою історію сповіщень про це оголошення. Для стеження це особливо помітно
 * в статусі `deleted`: картка лишається саме для того, щоб історія мала
 * джерело, і видалення прибирає її остаточно.
 */
export function DeleteWatchDialog({ watchId, title }: { watchId: number; title: string }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [pending, startTransition] = useTransition();

  const confirmDelete = () => {
    startTransition(async () => {
      const result = await deleteWatchAction(watchId);
      if (!result.ok) {
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        const copy = watchErrorCopy(result);
        toast.error(copy.message, copy.hint ? { description: copy.hint } : undefined);
        return;
      }
      setOpen(false);
      toast.success("Стеження видалено");
      router.refresh();
    });
  };

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger
        render={
          <Button
            variant="ghost"
            size="icon"
            className="text-muted-foreground hover:text-destructive"
            aria-label={`Видалити стеження за «${title}»`}
          >
            <Trash2Icon aria-hidden />
          </Button>
        }
      />
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Видалити стеження?</AlertDialogTitle>
          <AlertDialogDescription>
            «{title}» зникне зі списку разом з історією сповіщень про це оголошення. Скасувати це
            буде неможливо.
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
