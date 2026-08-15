"use client";

import { TriangleAlertIcon } from "lucide-react";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";

/** Остання лінія оборони: неспійманий виняток у будь-якій сторінці цієї гілки. */
export default function AppError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div
      role="alert"
      className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center"
    >
      <TriangleAlertIcon aria-hidden className="text-destructive size-8" />
      <div className="space-y-1">
        <h1 className="font-heading text-lg font-medium">Щось пішло не так</h1>
        <p className="text-muted-foreground max-w-md text-sm">
          Сторінку не вдалося показати. Спробуйте ще раз — якщо не допоможе, перевірте, чи піднятий
          бекенд.
        </p>
      </div>
      <Button onClick={reset}>Спробувати ще раз</Button>
    </div>
  );
}
