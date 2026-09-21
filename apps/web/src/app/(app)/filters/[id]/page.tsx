import { ArrowLeftIcon, Trash2Icon } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ApiErrorState } from "@/components/api-error-state";
import { DeleteFilterDialog } from "@/components/filters/delete-filter-dialog";
import { FilterForm } from "@/components/filters/filter-form";
import { Button } from "@/components/ui/button";
import { readMinCheckInterval } from "@/lib/auth/me";
import { pageTitle } from "@/lib/brand";
import { getFilter } from "@/lib/filters/data";
import { FILTERS_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: pageTitle("Редагування фільтра") };

export const dynamic = "force-dynamic";

export default async function EditFilterPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const filterId = Number(id);
  if (!Number.isSafeInteger(filterId) || filterId < 1) {
    notFound();
  }

  // Паралельно: сам фільтр і число полиці, від якого залежать пресети
  // інтервалу у формі. Запити незалежні, і `/me` тут майже завжди безкоштовний
  // — його вже прочитав каркас цієї ж сторінки (`readMe` обгорнутий у `cache`).
  const [result, minCheckIntervalSeconds] = await Promise.all([
    getFilter(filterId),
    readMinCheckInterval(),
  ]);
  if (!result.ok) {
    // Чужий фільтр бекенд віддає як 404 — так само, як неіснуючий.
    if (result.failure.status === 404) {
      notFound();
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити фільтр" />;
  }

  const filter = result.data;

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
        <div className="flex items-start gap-3">
          <h1 className="font-heading mr-auto text-2xl font-semibold tracking-tight break-words">
            {filter.name}
          </h1>
          <DeleteFilterDialog
            filterId={filter.id}
            filterName={filter.name}
            redirectAfterDelete
            trigger={
              <Button variant="destructive" size="sm">
                <Trash2Icon aria-hidden data-icon="inline-start" />
                <span className="max-sm:sr-only">Видалити</span>
              </Button>
            }
          />
        </div>
      </div>

      <FilterForm filter={filter} minCheckIntervalSeconds={minCheckIntervalSeconds} />
    </div>
  );
}
