"use client";

import { useRouter } from "next/navigation";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export interface FilterOption {
  value: string;
  label: string;
  /** Готове посилання: збирає його сервер, щоб сюди не їхала функція. */
  href: string;
}

/**
 * Вибір фільтра над історією.
 *
 * Клієнтський рівно заради навігації: Base UI Select — не `<form>`, сам він
 * нікуди не переходить. Решта фільтрів на сторінці — звичайні посилання, і
 * стан однаково живе в URL, а не тут.
 */
export function FilterSelect({ options, value }: { options: FilterOption[]; value: string }) {
  const router = useRouter();
  // Фільтр могли видалити, а посилання на нього лишитися в закладках —
  // тоді селектор показує «усі», а не порожній тригер.
  const selected = options.some((option) => option.value === value) ? value : "all";

  return (
    <Select
      items={options}
      value={selected}
      onValueChange={(next) => {
        const option = options.find((candidate) => candidate.value === next);
        if (option) {
          router.push(option.href);
        }
      }}
    >
      <SelectTrigger aria-label="Фільтр" className="h-9 w-full sm:w-64">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
