import { ClipboardListIcon } from "lucide-react";
import type { Metadata } from "next";

import { AuditList } from "@/components/admin/audit-list";
import { MfaRequired } from "@/components/admin/mfa-required";
import { OffsetPagination } from "@/components/admin/offset-pagination";
import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { AUDIT_PAGE_SIZE, auditPageHref, parseAuditOffset } from "@/lib/admin/audit-params";
import { listAudit } from "@/lib/admin/data";

export const metadata: Metadata = { title: "Журнал дій — Адмінка" };

export const dynamic = "force-dynamic";

/**
 * Журнал адміністративних дій — стрічка того, що робила адміністрація.
 *
 * 🔴 **Доступний обом ролям, і це підзвітність, а не пільга.** Модератор
 * бачить тут і власні дії, і дії суперадмінів. Журнал, у який може заглянути
 * лише той, хто над тобою, — це не журнал, а звіт.
 *
 * ⚠️ **Гортання «далі / назад», а не нумерація сторінок.** `AdminAuditPage`
 * не віддає `total` навмисно: `count(*)` по журналу, який росте роками, коштує
 * повного проходу таблиці на кожне натискання. Без підсумку номер останньої
 * сторінки невідомий, тож нумерація тут була б вигаданою.
 *
 * ⚠️ **Остання сторінка рівно на `limit` дає одне зайве натискання в
 * порожнечу**: `has_more` виводиться з повноти сторінки, і повна остання
 * виглядає як «є ще». Це відомий компроміс — сторінка на ньому не ламається,
 * а чесно каже, що далі нічого немає.
 */
export default async function AdminAuditPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const offset = parseAuditOffset((await searchParams).offset);
  const result = await listAudit(offset);

  if (!result.ok) {
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити журнал" />;
  }

  const { items, has_more: hasMore } = result.data;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-xl font-medium">Журнал адміністративних дій</h1>
        <p className="text-muted-foreground text-sm">
          Хто з адміністрації що зробив, коли й навіщо. Записи незмінні й переживають видалення
          акаунтів — і чужих, і власних. Журнал бачать обидві ролі, включно з власними діями.
        </p>
      </div>

      {items.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-14 text-center">
          <ClipboardListIcon aria-hidden className="text-muted-foreground size-10" />
          <p className="font-medium">
            {offset > 0 ? "Далі записів немає" : "Журнал поки що порожній"}
          </p>
          <p className="text-muted-foreground max-w-md text-sm leading-relaxed">
            {offset > 0
              ? "Ви дійшли до кінця стрічки. Поверніться назад, щоб побачити попередні записи."
              : "Тут з'явиться перший запис, щойно хтось із адміністрації заблокує акаунт, змінить полицю або видасть роль."}
          </p>
        </div>
      ) : (
        <AuditList items={items} />
      )}

      <OffsetPagination
        label="Сторінки журналу"
        pageSize={AUDIT_PAGE_SIZE}
        offset={offset}
        shown={items.length}
        hasMore={hasMore}
        hrefFor={auditPageHref}
        previousLabel="Новіші"
        nextLabel="Старіші"
      />

      <InfoNote>
        Підсумкової кількості записів тут немає навмисно: журнал росте роками, і рахувати його
        цілком на кожне гортання коштувало б дорожче за саму сторінку. Тому — «далі» й «назад», без
        номерів сторінок. Остання сторінка, заповнена рівно до кінця, дасть одне натискання «далі» в
        порожнечу — це не поломка.
      </InfoNote>
    </div>
  );
}
