import { TriangleAlertIcon } from "lucide-react";

import { RefreshButton } from "@/components/refresh-button";
import type { ApiFailure } from "@/lib/api/errors";

/** Що показати, коли запит до API не вдався: текст помилки і кнопка «спробувати ще». */
export function ApiErrorState({ failure, title }: { failure: ApiFailure; title?: string }) {
  return (
    <div
      role="alert"
      className="border-destructive/30 bg-destructive/5 flex flex-col items-start gap-3 rounded-xl border p-6"
    >
      <div className="flex items-center gap-2">
        <TriangleAlertIcon aria-hidden className="text-destructive size-5 shrink-0" />
        <h2 className="font-medium">{title ?? "Не вдалося завантажити дані"}</h2>
      </div>
      <p className="text-muted-foreground text-sm">{failure.message}</p>
      <RefreshButton />
    </div>
  );
}
