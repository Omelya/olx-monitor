import { ArrowLeftIcon } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { FilterForm } from "@/components/filters/filter-form";
import { VerifyEmailNotice } from "@/components/verify-email-notice";
import { isEmailVerified, readMinCheckInterval } from "@/lib/auth/me";
import { pageTitle } from "@/lib/brand";
import { FILTERS_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: pageTitle("Новий фільтр") };

// Форма показується або ні залежно від стану акаунта, а той міняється поза цією
// сторінкою (підтвердження відкривають із листа, часто з іншого пристрою).
export const dynamic = "force-dynamic";

/**
 * Форма створення фільтра.
 *
 * Непідтвердженій пошті форми тут немає взагалі — на відміну від списку, де
 * кнопка лишається неактивною. Кнопку видно поруч із поясненням, а сюди можна
 * прийти прямим посиланням, і десяток заповнених полів, які на «Зберегти»
 * впруться в `403`, — найгірший із можливих способів про це повідомити.
 */
export default async function NewFilterPage() {
  // Обидва числа з того самого `/me`, який `readMe` кешує на час запиту.
  const [canCreate, minCheckIntervalSeconds] = await Promise.all([
    isEmailVerified(),
    readMinCheckInterval(),
  ]);

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <Link
          href={FILTERS_ROUTE}
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm text-sm focus-visible:ring-3 focus-visible:outline-none"
        >
          <ArrowLeftIcon aria-hidden className="size-4" />
          До списку
        </Link>
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Новий фільтр</h1>
      </div>

      {canCreate ? (
        <FilterForm minCheckIntervalSeconds={minCheckIntervalSeconds} />
      ) : (
        <VerifyEmailNotice>
          Щоб створити фільтр, підтвердіть пошту акаунта — ми надішлемо посилання на адресу, якою ви
          входите.
        </VerifyEmailNotice>
      )}
    </div>
  );
}
