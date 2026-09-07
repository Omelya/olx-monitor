import { UsersIcon } from "lucide-react";
import type { Metadata } from "next";

import { MfaRequired } from "@/components/admin/mfa-required";
import { OffsetPagination } from "@/components/admin/offset-pagination";
import { UsersFilters } from "@/components/admin/users-filters";
import { UsersTable } from "@/components/admin/users-table";
import { ApiErrorState } from "@/components/api-error-state";
import { listUsers } from "@/lib/admin/data";
import {
  isUsersNarrowed,
  parseUsersQuery,
  usersPageHref,
  USERS_PAGE_SIZE,
  type SearchParams,
} from "@/lib/admin/users-params";

export const metadata: Metadata = { title: "Користувачі — Адмінка" };

// Список людей і їхніх агрегатів — кешувати нічого: його відкривають, щоб
// побачити стан просто зараз, і одразу після дії над акаунтом.
export const dynamic = "force-dynamic";

/**
 * Перелік користувачів: пошук, фільтри, гортання — усе в адресі.
 *
 * Стан живе в `?email=&role=&plan=&activity=&offset=`, тобто зріз
 * пересилається одним посиланням і переживає «назад». Той самий підхід, що в
 * розділі «Історія» (`lib/notifications/params.ts`), і з тих самих причин.
 *
 * 🔴 **Числа підписані чесно** — див. `components/admin/users-table.tsx`:
 * «оголошення в роботі» — це живі оголошення під увімкненими фільтрами, а
 * навантаження рахується лише за фільтрами, які ще існують. Обидві межі
 * названі на екрані, а не лише в коді: за цими числами ухвалюють рішення про
 * людей.
 *
 * ⚠️ **Дій зі списку немає навмисно.** Блокування живе в картці, куди треба
 * зайти свідомо: одноклікова дія з переліку перетворює ручне рішення на
 * механічне.
 */
export default async function AdminUsersPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const query = parseUsersQuery(await searchParams);
  const result = await listUsers(query);

  if (!result.ok) {
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити користувачів" />;
  }

  const { items, total, has_more: hasMore } = result.data;
  // Зсув за межі вибірки (закладка на стару сторінку) — теж «нічого не
  // підійшло», а не «користувачів немає».
  const narrowed = isUsersNarrowed(query) || query.offset > 0;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-xl font-medium">Користувачі</h1>
        <p className="text-muted-foreground text-sm">
          {total.toLocaleString("uk-UA")} акаунтів під поточними фільтрами. Клік на пошту відкриває
          картку — дії над акаунтом живуть там.
        </p>
      </div>

      <UsersFilters query={query} />

      {items.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-14 text-center">
          <UsersIcon aria-hidden className="text-muted-foreground size-10" />
          <p className="font-medium">
            {narrowed ? "Під ці умови нічого не підійшло" : "Користувачів ще немає"}
          </p>
          <p className="text-muted-foreground max-w-md text-sm leading-relaxed">
            {narrowed
              ? "Спробуйте прибрати частину фільтрів або пошукати за коротшим фрагментом пошти — пошук шукає підрядок, а не збіг цілком."
              : "Тут з'являться акаунти, щойно хтось зареєструється."}
          </p>
        </div>
      ) : (
        <>
          <UsersTable items={items} />
          <OffsetPagination
            label="Сторінки переліку користувачів"
            pageSize={USERS_PAGE_SIZE}
            offset={query.offset}
            shown={items.length}
            hasMore={hasMore}
            total={total}
            hrefFor={(offset) => usersPageHref(query, offset)}
          />
        </>
      )}
    </div>
  );
}
