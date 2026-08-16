"use client";

import { RefreshCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";

/**
 * «Спробувати ще раз» на сторінці «немає зв'язку».
 *
 * Саме `location.reload()`, а не `router.refresh()`: сторінку віддав service
 * worker замість тієї, куди людина йшла, і адреса в рядку лишилася **її** —
 * тож перезавантаження повторює початкову навігацію. `router.refresh()`
 * оновлював би саму сторінку-заглушку, тобто не робив би нічого корисного.
 */
export function OfflineRetry() {
  return (
    <Button size="lg" onClick={() => window.location.reload()}>
      <RefreshCwIcon aria-hidden data-icon="inline-start" />
      Спробувати ще раз
    </Button>
  );
}
