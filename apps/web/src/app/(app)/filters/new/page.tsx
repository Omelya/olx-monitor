import { ArrowLeftIcon } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";

import { FilterForm } from "@/components/filters/filter-form";
import { FILTERS_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: "Новий фільтр — OLX Monitor" };

export default function NewFilterPage() {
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

      <FilterForm />
    </div>
  );
}
