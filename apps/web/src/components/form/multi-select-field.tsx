"use client";

import { useId, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import { MultiSelect, type MultiSelectOption } from "@/components/ui/multi-select";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";

import { fieldErrorMessage } from "./field-error-message";

/**
 * Множинний вибір, під'єднаний до `react-hook-form`. API-близнюк
 * `SelectField`/`ComboboxField` — саме тому робота з довідником (плейсхолдер
 * на час завантаження, `disabled`) виглядає так само, як там.
 *
 * Значення поля — масив рядків (`string[]`), без обгортки `asList`: множинний
 * вибір і так завжди масив, на відміну від одиночного `SelectField`, де це
 * окремий режим під індексовані параметри OLX.
 */
export function MultiSelectField({
  name,
  label,
  options,
  description,
  placeholder,
  disabled = false,
  isLoading = false,
}: {
  name: string;
  label: string;
  options: readonly MultiSelectOption[];
  description?: ReactNode;
  placeholder?: string;
  disabled?: boolean;
  isLoading?: boolean;
}) {
  const { control, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();
  const descriptionId = `${id}-description`;
  const errorId = `${id}-error`;

  return (
    <Field data-invalid={error ? true : undefined}>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <Controller
        control={control}
        name={name}
        render={({ field }) => (
          <MultiSelect
            id={id}
            ref={field.ref}
            onBlur={field.onBlur}
            options={options}
            value={Array.isArray(field.value) ? field.value : []}
            onValueChange={field.onChange}
            placeholder={isLoading ? "Завантажуємо…" : placeholder}
            disabled={disabled}
            isLoading={isLoading}
            aria-invalid={error ? true : undefined}
            aria-describedby={
              [description ? descriptionId : null, error ? errorId : null]
                .filter(Boolean)
                .join(" ") || undefined
            }
          />
        )}
      />
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{error}</FieldError>
    </Field>
  );
}
