import { PlusIcon } from "lucide-react";
import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { ButtonLink } from "@/components/button-link";
import { FilterCard } from "@/components/filters/filter-card";
import { FiltersEmptyState } from "@/components/filters/filters-empty-state";
import { VerifyEmailNotice } from "@/components/verify-email-notice";
import { isEmailVerified } from "@/lib/auth/me";
import { pageTitle } from "@/lib/brand";
import { hasCategoryParams } from "@/lib/filters/category-params";
import { categoryFilterLabels, filterLocationNames, listFilters } from "@/lib/filters/data";
import { NEW_FILTER_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: pageTitle("Мої фільтри") };

// Список залежить від користувача й змінюється щохвилини — кешувати нема чого.
export const dynamic = "force-dynamic";

export default async function FiltersPage() {
  // `/me` тут не додає запиту — layout уже зробив його, і `isEmailVerified`
  // бере відповідь із кешу того самого рендеру (`lib/auth/me.ts`).
  const [result, canCreate] = await Promise.all([listFilters(), isEmailVerified()]);

  if (!result.ok) {
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити фільтри" />;
  }

  const filters = result.data;
  // Обидва довідники — по одному разу на рендер списку, паралельно й незалежно:
  // назви категорійних фільтрів і назви категорії з гео потрібні різним
  // ярликам, але жоден із них не має права зупинити сторінку.
  const [labels, locationNames] = await Promise.all([
    // Тільки для фільтрів із категорійними параметрами: решті довідник не
    // потрібен, і зайвий запит на кожну сторінку списку теж.
    categoryFilterLabels(
      filters
        .filter((filter) => hasCategoryParams(filter.params))
        .map((filter) => filter.params.category_id)
        .filter((categoryId): categoryId is number => typeof categoryId === "number"),
    ),
    filterLocationNames(filters),
  ]);

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <div className="mr-auto">
          <h1 className="font-heading text-2xl font-semibold tracking-tight">Мої фільтри</h1>
          {filters.length > 0 ? (
            <p className="text-muted-foreground text-sm">
              {filters.filter((filter) => filter.is_active).length} з {filters.length} увімкнено
            </p>
          ) : null}
        </div>
        {filters.length > 0 ? (
          // Непідтверджена пошта — кнопка є, але неактивна: прибрати її означало
          // б лишити людину гадати, куди подівся «Новий фільтр». Чому саме так —
          // у `VerifyEmailNotice` нижче.
          <ButtonLink
            href={NEW_FILTER_ROUTE}
            aria-disabled={!canCreate}
            title={canCreate ? undefined : "Спершу підтвердіть пошту акаунта"}
            className={canCreate ? undefined : "pointer-events-none opacity-50"}
          >
            <PlusIcon aria-hidden data-icon="inline-start" />
            <span className="max-sm:sr-only">Новий фільтр</span>
          </ButtonLink>
        ) : null}
      </div>

      {canCreate ? null : (
        <VerifyEmailNotice>
          Щоб створювати фільтри, підтвердіть пошту акаунта. Наявні фільтри працюють як завжди — їх
          можна редагувати, вимикати й видаляти.
        </VerifyEmailNotice>
      )}

      {filters.length === 0 ? (
        <FiltersEmptyState canCreate={canCreate} />
      ) : (
        <ul className="space-y-3">
          {filters.map((filter) => (
            <FilterCard
              key={filter.id}
              filter={filter}
              categoryFilterLabels={labels}
              locationNames={locationNames}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
