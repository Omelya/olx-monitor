import { ChevronRightIcon } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import type { SuspiciousAccountRead } from "@/lib/api/types";
import { SIGNAL_LABEL } from "@/lib/admin/labels";
import { adminUserRoute } from "@/lib/routes";

/**
 * Один рядок переліку підозрілих.
 *
 * 🔴 **`signals` показані повністю й одразу, а не під розгортанням.** Скор без
 * підстав — це вирок без суду: число «50» не дає з чим не погодитися, а саме
 * незгода людини й замінює тут автоматику (див. докстрінг
 * `app/services/antifraud.py`). Тому кожна підстава стоїть окремим рядком, із
 * власною вагою й цифрами, які можна перевірити самостійно.
 *
 * 🔴 **Тексти пояснень беруться з відповіді API дослівно.** Вони написані на
 * бекенді разом із порогами й **містять названі межі кожного сигналу** —
 * «одну адресу поділяють NAT провайдера, гуртожиток та звичайна сім'я», «так
 * само виглядає ЖЕРТВА чужого перебору». Переказ своїми словами розійшовся б
 * із порогами при першій же зміні конфіга, а разом із ними зникло б і
 * застереження.
 *
 * 🔴 **Рядок не фарбується червоним, і слів «шахрай» чи «порушник» тут
 * немає.** Це підозра, а не встановлений факт. Червоний рядок читається як
 * вирок ще до того, як людина прочитає підстави, — і тоді підстави
 * підганяються під висновок, а не навпаки. Єдине, що виділено кольором, —
 * позначка «вже заблоковано»: вона про **нашу** дію, а не про людину.
 *
 * ⚠️ **Дій із рядка немає навмисно.** Блокування живе в картці акаунта, куди
 * веде посилання. Кнопка «заблокувати» просто в переліку перетворила б ручне
 * рішення на механічне — а це прямо суперечить рішенню власника, за яким
 * сервіс за цим переліком не робить нічого автоматично.
 */

/** Мить у місцевому часі. */
function moment(iso: string): string {
  return new Date(iso).toLocaleString("uk-UA", { dateStyle: "short", timeStyle: "short" });
}

/**
 * Підписи ключів `evidence` — цифр, з яких зроблено висновок.
 *
 * Потрібні рівно для того, щоб доказ можна було **перевірити**, а не повірити
 * йому: «поріг 3 · акаунтів 5» одразу показує, наскільки саме перевищено межу.
 * Невідомий ключ показується як є — нове поле в доказі краще побачити сирим,
 * ніж не побачити взагалі.
 */
const EVIDENCE_LABEL: Record<string, string> = {
  subnet: "підмережа",
  normalized_email: "скринька",
  ip: "адреса",
  accounts: "акаунтів",
  registrations: "реєстрацій",
  failures: "відмов",
  threshold: "поріг",
  window_hours: "вікно, год",
  scope: "рахували за",
};

const SCOPE_LABEL: Record<string, string> = { user: "акаунтом", ip: "адресою" };

function evidenceText(evidence: Record<string, unknown>): string {
  return Object.entries(evidence)
    .map(([key, value]) => {
      const label = EVIDENCE_LABEL[key] ?? key;
      const shown =
        key === "scope" && typeof value === "string" ? (SCOPE_LABEL[value] ?? value) : value;
      return `${label} ${String(shown)}`;
    })
    .join(" · ");
}

export function SuspiciousRow({ account }: { account: SuspiciousAccountRead }) {
  // Кластер обрізаний стелею — показуємо, скількох не видно, а не робимо
  // вигляд, що їх немає.
  const hiddenInCluster = account.cluster_size - account.cluster.length;

  return (
    <li className="flex flex-col gap-3 rounded-xl border px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href={adminUserRoute(account.user_id)}
              className="focus-visible:ring-ring rounded-sm font-medium break-all hover:underline focus-visible:ring-3 focus-visible:outline-none"
            >
              {account.email}
            </Link>
            {account.is_active ? null : <Badge variant="destructive">Уже заблоковано</Badge>}
          </div>
          <p className="text-muted-foreground text-xs">
            Зареєстровано {moment(account.created_at)}
            {account.last_seen_at ? <> · остання дія {moment(account.last_seen_at)}</> : null}
            {account.last_ip ? <> · з {account.last_ip}</> : null}
          </p>
        </div>
        <div className="flex flex-col items-end gap-0.5">
          <span className="font-heading text-2xl tabular-nums">{account.score}</span>
          <span className="text-muted-foreground text-xs">сума ваг підстав</span>
        </div>
      </div>

      <ul className="flex flex-col gap-2">
        {account.signals.map((signal) => (
          <li key={`${signal.code}-${signal.detail}`} className="bg-muted/40 rounded-lg px-3 py-2">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="text-sm font-medium">
                {SIGNAL_LABEL[signal.code] ?? signal.code}
              </span>
              {/* Код лишається на екрані поруч із підписом: за ним шукають у
                  коді й у логах, і зникнути він не має. */}
              <span className="text-muted-foreground font-mono text-xs">{signal.code}</span>
              <span className="text-muted-foreground text-xs">+{signal.weight} до скора</span>
            </div>
            {/* Текст із бекенда дослівно: у ньому вже є цифри й межі сигналу. */}
            <p className="mt-1 text-sm leading-relaxed">{signal.detail}</p>
            <p className="text-muted-foreground mt-1 text-xs tabular-nums">
              {evidenceText(signal.evidence)}
            </p>
          </li>
        ))}
      </ul>

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="text-muted-foreground text-xs">
          Пов&apos;язані акаунти ({account.cluster_size}):{" "}
          <span className="tabular-nums">
            {account.cluster.map((id, index) => (
              <span key={id}>
                {index > 0 ? ", " : null}
                <Link href={adminUserRoute(id)} className="hover:underline">
                  #{id}
                </Link>
              </span>
            ))}
          </span>
          {hiddenInCluster > 0 ? <> і ще {hiddenInCluster} — перелік обрізано</> : null}
        </p>
        <Link
          href={adminUserRoute(account.user_id)}
          className="focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm text-xs font-medium hover:underline focus-visible:ring-3 focus-visible:outline-none"
        >
          Розібратися в картці
          <ChevronRightIcon aria-hidden className="size-3.5" />
        </Link>
      </div>
    </li>
  );
}
