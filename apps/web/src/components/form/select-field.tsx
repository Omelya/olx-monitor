"use client";

import { useId, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import { Field, FieldDescription, FieldError } from "@/components/ui/field";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

import { FieldLabelWithHint } from "./field-label-hint";
import { fieldErrorMessage } from "./field-error-message";

export interface SelectFieldOption {
  value: string;
  label: string;
}

/**
 * Випадний список, під'єднаний до `react-hook-form`.
 *
 * Через `Controller`, а не `register`: Base UI Select — це не `<select>`, він
 * повідомляє про вибір через `onValueChange`, а не через подію `change`.
 */
export function SelectField({
  name,
  label,
  options,
  description,
  hint,
  placeholder,
  asList = false,
}: {
  name: string;
  label: string;
  options: readonly SelectFieldOption[];
  description?: ReactNode;
  /** Довге пояснення під значком «ⓘ» біля підпису (`FieldLabelWithHint`). */
  hint?: ReactNode;
  placeholder?: string;
  /**
   * Тримати значення списком із 0–1 елемента замість рядка.
   *
   * Потрібно категорійним фільтрам OLX: одиночний `select` передається як
   * `name[0]=значення` — тим самим масивом, що й множинний вибір
   * (`docs/olx-api/category-filters-design.md`, §1.1). Індекс додає бекенд, і
   * лише спискам (`app/olx/params.py::_indexed`), тому скаляр із форми поїхав
   * би в OLX без нього.
   */
  asList?: boolean;
}) {
  const { control, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();
  const descriptionId = `${id}-description`;
  const errorId = `${id}-error`;

  return (
    <Field data-invalid={error ? true : undefined}>
      <FieldLabelWithHint htmlFor={id} label={label} hint={hint} />
      <Controller
        control={control}
        name={name}
        render={({ field }) => (
          <Select
            // `items` дає SelectValue готову підпис-мапу — інакше в тригері
            // світилося б сире значення на кшталт `600`.
            items={options}
            value={asList ? String(asFirst(field.value)) : String(field.value ?? "")}
            onValueChange={(value) =>
              field.onChange(asList ? (value === "" ? [] : [value]) : value)
            }
          >
            <SelectTrigger
              id={id}
              ref={field.ref}
              onBlur={field.onBlur}
              aria-invalid={error ? true : undefined}
              aria-describedby={
                [description ? descriptionId : null, error ? errorId : null]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              className="h-10 w-full md:h-9"
            >
              <SelectValue placeholder={placeholder} />
            </SelectTrigger>
            <SelectContent>
              {options.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      />
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{error}</FieldError>
    </Field>
  );
}

/** Перше значення списку або порожній рядок — для `asList`. */
function asFirst(value: unknown): string {
  return (Array.isArray(value) ? (value[0] ?? "") : "") as string;
}
