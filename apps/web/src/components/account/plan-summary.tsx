import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import type { AccountProfile } from "@/lib/auth/me";
import { formatCheckInterval } from "@/lib/format";
import { PLAN_AXES, PLAN_CHANGE_NOTE, planLabel, webhookLabel } from "@/lib/plans/contract";
import { PLANS_ROUTE } from "@/lib/routes";

/**
 * «Що в мене зараз» — полиця цієї людини й чотири її числа.
 *
 * Усе показане приходить із `GET /me` (`AccountProfile`), а не з довідника
 * полиць: профіль уже містить готові межі **саме цієї людини**, і тлумачити
 * назву полиці через сітку означало б завести другу правду, яка розійдеться
 * мовчки — щойно комусь виставлять індивідуальний ліміт (див. докстрінг
 * `AccountProfile.plan`).
 *
 * ⚠️ `profile === undefined` (`/me` не відповів) — це **порожній блок**, а не
 * «безкоштовна». Доктрина `auth/me.ts` fail-open тут читається дослівно:
 * непрочитаний профіль нічого не забороняє, але й нічого не стверджує. Сказати
 * людині з платною полицею «у вас безкоштовна» — збрехати їй про стан її ж
 * акаунта; порожнє місце з посиланням на сітку такої шкоди не робить.
 *
 * Кнопки переходу тут немає навмисно — див. `PLAN_CHANGE_NOTE`.
 */
export function PlanSummary({ profile }: { profile: AccountProfile | undefined }) {
  if (!profile) {
    return (
      <div className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Не вдалося дізнатися вашу полицю. Перезавантажте сторінку — або подивіться, чим полиці
          різняться, у <PlansLink />.
        </p>
      </div>
    );
  }

  const rows: { label: string; value: string }[] = [
    { label: PLAN_AXES.maxActiveFilters, value: String(profile.maxActiveFilters) },
    { label: PLAN_AXES.maxActiveWatches, value: String(profile.maxActiveWatches) },
    {
      label: PLAN_AXES.minCheckInterval,
      value: formatCheckInterval(profile.minCheckIntervalSeconds),
    },
    { label: PLAN_AXES.webhook, value: webhookLabel(profile.webhookAllowed) },
  ];

  return (
    <div className="space-y-4">
      <Badge variant="secondary">{planLabel(profile.plan)}</Badge>

      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        {rows.map(({ label, value }) => (
          <div key={label} className="flex items-baseline justify-between gap-3">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="font-medium">{value}</dd>
          </div>
        ))}
      </dl>

      <p className="text-muted-foreground text-sm">
        {PLAN_CHANGE_NOTE} Чим полиці різняться — у <PlansLink />.
      </p>
    </div>
  );
}

/** Посилання на сітку — з шапки на неї потрапити не можна (там і так немає місця). */
function PlansLink() {
  return (
    <Link href={PLANS_ROUTE} className="text-primary underline-offset-4 hover:underline">
      порівнянні полиць
    </Link>
  );
}
