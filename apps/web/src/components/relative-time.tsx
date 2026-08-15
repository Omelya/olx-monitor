"use client";

import { useEffect, useState } from "react";

import { formatDateTime, formatRelativeTime } from "@/lib/format";

/**
 * «5 хвилин тому» з абсолютною датою в підказці.
 *
 * Перший рендер (і серверний, і гідратація) — абсолютна дата у фіксованому
 * поясі: вона однакова скрізь. На відносну перемикаємось уже після монтування,
 * інакше рендер на сервері й у браузері розійшовся б на секундах.
 */
export function RelativeTime({ iso }: { iso: string }) {
  const [label, setLabel] = useState(() => formatDateTime(iso));

  useEffect(() => {
    setLabel(formatRelativeTime(iso));
  }, [iso]);

  return (
    <time dateTime={iso} title={formatDateTime(iso)}>
      {label}
    </time>
  );
}
