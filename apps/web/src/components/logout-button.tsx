"use client";

import { LogOutIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTransition } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Вихід через Route Handler: тільки серверна частина може стерти
 * httpOnly-куки й погасити токени на бекенді.
 */
export function LogoutButton() {
  const router = useRouter();
  const [pending, startTransition] = useTransition();

  const logout = async () => {
    try {
      await fetch("/api/auth/logout", { method: "POST" });
    } catch {
      toast.error("Не вдалося вийти. Перевірте з'єднання.");
      return;
    }
    startTransition(() => {
      router.replace(LOGIN_ROUTE);
      // Без refresh() у кеші роутера лишилися б сторінки попереднього користувача.
      router.refresh();
    });
  };

  return (
    <Button variant="ghost" size="sm" onClick={logout} disabled={pending}>
      {pending ? <Spinner aria-hidden /> : <LogOutIcon aria-hidden data-icon="inline-start" />}
      <span className="max-sm:sr-only">Вийти</span>
    </Button>
  );
}
