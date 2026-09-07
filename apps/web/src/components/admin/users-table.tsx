import Link from "next/link";

import { AccessBadges, PlanBadge, RoleBadge } from "@/components/admin/user-badges";
import { InfoNote } from "@/components/info-note";
import type { AdminUserRead } from "@/lib/api/types";
import { adminUserRoute } from "@/lib/routes";

/**
 * Таблиця користувачів із агрегатами.
 *
 * 🔴 **Заголовки колонок кажуть, що саме порахували, а не як воно
 * називається.** Це головна вимога екрана: адміністратор дивиться на число й
 * ухвалює рішення про людину, тож «Оголошення» без уточнення читалося б як
 * «усе, що фільтри колись знайшли» — а це інша, значно більша величина. Два
 * місця, де різниця найдорожча:
 *
 * * **«Оголошення в роботі»** — це **живі** оголошення (`listings.status =
 *   'active'`) під **увімкненими** фільтрами. Зняте вчора оголошення звідси
 *   зникає, а не додається до підсумку; інакше число росло б назавжди й нічого
 *   не означало.
 * * **«Запити до OLX за добу»** рахуються **лише за фільтрами, які ще
 *   існують**. Видалили фільтр — його вчорашні походи зникли з цього числа.
 *   Це не історичний підсумок по акаунту, а оцінка «скільки він коштує нам
 *   зараз».
 *
 * Ці ж пояснення повторені врізкою під таблицею — заголовок колонки вміщає
 * назву, але не межі величини, а `title` на заголовку не побачить ні той, хто
 * читає з телефона, ні скрінрідер у режимі таблиці.
 *
 * ⚠️ **Рядок веде на картку, а не розкривається.** Дії живуть у картці, і
 * навмисно: список — це місце, де шукають, а не де блокують.
 */

/** Число з розділювачами розрядів: `1440` → `1 440`. */
function count(value: number): string {
  return value.toLocaleString("uk-UA");
}

/** Дата реєстрації — без часу, він тут нічого не додає. */
function day(iso: string): string {
  return new Date(iso).toLocaleDateString("uk-UA", { dateStyle: "short" });
}

const NUMERIC = "px-3 py-2 text-right tabular-nums";

export function UsersTable({ items }: { items: AdminUserRead[] }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full min-w-[52rem] border-collapse text-sm">
          <thead>
            <tr className="bg-muted/50 text-muted-foreground text-left text-xs">
              <th scope="col" className="px-3 py-2 font-medium">
                Акаунт
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Фільтри
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Стеження
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Оголошення в роботі
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Сповіщень за добу
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Запитів до OLX за добу
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Зареєстровано
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((user) => (
              <tr key={user.id} className="hover:bg-muted/40 border-t align-top">
                <th scope="row" className="max-w-xs px-3 py-2 text-left font-normal">
                  <Link
                    href={adminUserRoute(user.id)}
                    className="focus-visible:ring-ring rounded-sm font-medium hover:underline focus-visible:ring-3 focus-visible:outline-none"
                  >
                    {user.email}
                  </Link>
                  <div className="mt-1 flex flex-wrap items-center gap-1">
                    <RoleBadge role={user.role} />
                    <PlanBadge plan={user.plan} />
                    <AccessBadges isActive={user.is_active} isDeleted={user.is_deleted} />
                    {user.email_verified ? null : (
                      <span className="text-muted-foreground text-xs">пошту не підтверджено</span>
                    )}
                  </div>
                </th>
                <td className={NUMERIC}>{count(user.aggregates.active_filters)}</td>
                <td className={NUMERIC}>{count(user.aggregates.active_watches)}</td>
                <td className={NUMERIC}>{count(user.aggregates.listings_in_progress)}</td>
                <td className={NUMERIC}>{count(user.aggregates.notifications_last_day)}</td>
                <td className={NUMERIC}>{count(user.aggregates.load.olx_requests)}</td>
                <td className="text-muted-foreground px-3 py-2 text-right whitespace-nowrap">
                  {day(user.created_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <InfoNote>
        <strong>«Оголошення в роботі»</strong> — це живі оголошення (не зняті й не заархівовані),
        які зараз знаходять <strong>увімкнені</strong> фільтри цієї людини, а не все, що фільтр
        колись знайшов. <strong>«Запитів до OLX за добу»</strong> рахується лише за фільтрами, які{" "}
        <strong>ще існують</strong>: видалений фільтр забирає свої вчорашні походи з цього числа.
        Тобто це «скільки акаунт коштує нам зараз», а не історичний підсумок по ньому.
      </InfoNote>
    </div>
  );
}
