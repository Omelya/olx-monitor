"use client";

import { useEffect, useState } from "react";

import { formatDateTime, formatDateTimeFull, formatRelativeTime } from "@/lib/format";

/**
 * «5 хвилин тому» з абсолютною датою в підказці.
 *
 * Перший рендер (і серверний, і гідратація) — абсолютна дата у фіксованому
 * поясі: вона однакова скрізь. На відносну перемикаємось уже після монтування,
 * інакше рендер на сервері й у браузері розійшовся б на секундах.
 *
 * У підказці — завжди повна дата **з роком** (`formatDateTimeFull`), навіть
 * коли в самому рядку року немає: підказка існує рівно для того, щоб зняти
 * здогадки, і «а це торік чи цьогоріч?» — перша з них.
 *
 * `withAbsolute` дописує ту саму дату поруч у дужках — «3 дні тому (8 вер.,
 * 18:51)». Це для списків, де дата є самим змістом рядка: підказка там не
 * рятує, бо на тач-екрані `title` не показує ніхто, а «3 дні тому» не
 * відповідає на питання «а коли саме». Дужки не дублюються, коли мітка вже
 * абсолютна: понад тиждень `formatRelativeTime` сам віддає дату.
 *
 * Усередині дужок — нерозривні пробіли (як у `formatMoney`): у вузькій колонці
 * плитки дата інакше рветься після коми й «(8 вер.,» лишається висіти саме в
 * кінці рядка, а «18:51)» їде на наступний.
 */
export function RelativeTime({
  iso,
  withAbsolute = false,
}: {
  iso: string;
  withAbsolute?: boolean;
}) {
  const [label, setLabel] = useState(() => formatDateTime(iso));

  useEffect(() => {
    setLabel(formatRelativeTime(iso));
  }, [iso]);

  const absolute = formatDateTime(iso);

  return (
    <time dateTime={iso} title={formatDateTimeFull(iso)}>
      {label}
      {withAbsolute && label !== absolute ? ` (${absolute.replace(/\s/g, " ")})` : null}
    </time>
  );
}
