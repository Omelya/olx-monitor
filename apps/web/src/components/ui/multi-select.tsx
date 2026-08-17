"use client";

import * as React from "react";
import { Combobox as ComboboxPrimitive } from "@base-ui/react";

import { cn } from "@/lib/utils";
import {
  ComboboxChip,
  ComboboxChips,
  ComboboxChipsInput,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxItem,
  ComboboxList,
  useComboboxAnchor,
} from "@/components/ui/combobox";
import { Spinner } from "@/components/ui/spinner";

/**
 * Множинний вибір поверх того самого `Combobox` із `@base-ui/react` — режим
 * `multiple` там уже вміє чіпи (`combobox.tsx` містить готові
 * `ComboboxChips`/`ComboboxChip` саме під цю задачу, просто досі без
 * споживача). Тут — лише композиція під конкретний випадок: попап
 * прикріплюється до рядка чіпів (`anchor`), а не до інпута, інакше при
 * переносі рядка список підказок «стрибав» би вбік.
 */

export interface MultiSelectOption {
  value: string;
  label: string;
}

function matches(option: MultiSelectOption, query: string): boolean {
  const needle = query.trim().toLowerCase();
  return needle === "" || option.label.toLowerCase().includes(needle);
}

export interface MultiSelectProps {
  value: string[];
  onValueChange: (value: string[]) => void;
  options: readonly MultiSelectOption[];
  placeholder?: string;
  disabled?: boolean;
  isLoading?: boolean;
  id?: string;
  className?: string;
  onBlur?: () => void;
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
}

export const MultiSelect = React.forwardRef<HTMLInputElement, MultiSelectProps>(
  function MultiSelect(
    {
      value,
      onValueChange,
      options,
      placeholder,
      disabled = false,
      isLoading = false,
      id,
      className,
      onBlur,
      "aria-invalid": ariaInvalid,
      "aria-describedby": ariaDescribedBy,
    },
    ref,
  ) {
    const anchor = useComboboxAnchor();
    // Обрані значення, яких нема (вже) у довіднику, все одно показуємо чіпом —
    // інакше редагування збереженого фільтра, поки довідник ще їде, тихо
    // губило б значення при першому ж збереженні форми.
    const selected = React.useMemo(
      () =>
        value.map((v) => options.find((option) => option.value === v) ?? { value: v, label: v }),
      [value, options],
    );
    const items = React.useMemo(() => {
      const missing = selected.filter((option) => !options.includes(option));
      return missing.length > 0 ? [...missing, ...options] : options;
    }, [selected, options]);

    return (
      <ComboboxPrimitive.Root
        items={items}
        multiple
        value={selected}
        onValueChange={(next: MultiSelectOption[]) => onValueChange(next.map((o) => o.value))}
        isItemEqualToValue={(a: MultiSelectOption, b: MultiSelectOption) => a.value === b.value}
        filter={matches}
        disabled={disabled || isLoading}
      >
        <ComboboxChips
          ref={anchor}
          className={cn(
            "has-disabled:bg-input/50 dark:has-disabled:bg-input/80 h-auto min-h-9 w-full has-disabled:opacity-50 md:min-h-8",
            className,
          )}
          data-invalid={ariaInvalid ? true : undefined}
        >
          {selected.map((option) => (
            <ComboboxChip key={option.value}>{option.label}</ComboboxChip>
          ))}
          {isLoading ? (
            <Spinner className="text-muted-foreground mx-1" />
          ) : (
            <ComboboxChipsInput
              id={id}
              ref={ref}
              onBlur={onBlur}
              placeholder={selected.length === 0 ? placeholder : undefined}
              aria-invalid={ariaInvalid}
              aria-describedby={ariaDescribedBy}
            />
          )}
        </ComboboxChips>
        <ComboboxContent anchor={anchor}>
          <ComboboxEmpty>Нічого не знайдено</ComboboxEmpty>
          <ComboboxList>
            {(option: MultiSelectOption) => (
              <ComboboxItem key={option.value} value={option}>
                {option.label}
              </ComboboxItem>
            )}
          </ComboboxList>
        </ComboboxContent>
      </ComboboxPrimitive.Root>
    );
  },
);
