"use client";

import { useId, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import { Checkbox } from "@/components/ui/checkbox";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "@/components/ui/field";

import { fieldErrorMessage } from "./field-error-message";

/**
 * Один прапорець (значення поля — `boolean`) і група прапорців (значення —
 * масив рядків), обидва під'єднані до `react-hook-form`.
 *
 * Через `Controller`, а не `register`: Base UI Checkbox — це не `<input>`, він
 * повідомляє про зміну через `onCheckedChange`.
 */
export function CheckboxField({
  name,
  label,
  description,
}: {
  name: string;
  label: string;
  description?: ReactNode;
}) {
  const { control, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();
  const descriptionId = `${id}-description`;

  return (
    <Field orientation="horizontal" data-invalid={error ? true : undefined}>
      <Controller
        control={control}
        name={name}
        render={({ field }) => (
          <Checkbox
            id={id}
            checked={Boolean(field.value)}
            onCheckedChange={(checked) => field.onChange(checked)}
            onBlur={field.onBlur}
            aria-describedby={description ? descriptionId : undefined}
          />
        )}
      />
      <FieldLabel htmlFor={id} className="text-sm font-normal">
        {label}
      </FieldLabel>
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
    </Field>
  );
}

export interface CheckboxGroupOption {
  value: string;
  label: string;
}

/**
 * Група прапорців: значенням поля є масив обраних `value`.
 *
 * Кілька значень одного категорійного фільтра OLX об'єднує через **АБО**
 * (`docs/olx-api/README.md`, §4.3.3) — тому й чекбокси, а не другий селект.
 */
export function CheckboxGroupField({
  name,
  legend,
  options,
  description,
}: {
  name: string;
  legend: string;
  options: readonly CheckboxGroupOption[];
  description?: ReactNode;
}) {
  const { control, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();

  return (
    <FieldSet data-invalid={error ? true : undefined}>
      <FieldLegend variant="label">{legend}</FieldLegend>
      {description ? <FieldDescription>{description}</FieldDescription> : null}
      <Controller
        control={control}
        name={name}
        render={({ field }) => {
          const selected: string[] = Array.isArray(field.value) ? field.value : [];
          return (
            <FieldGroup className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {options.map((option) => (
                <Field key={option.value} orientation="horizontal">
                  <Checkbox
                    id={`${id}-${option.value}`}
                    checked={selected.includes(option.value)}
                    onCheckedChange={(checked) =>
                      field.onChange(
                        checked
                          ? [...selected, option.value]
                          : selected.filter((value) => value !== option.value),
                      )
                    }
                    onBlur={field.onBlur}
                  />
                  <FieldLabel htmlFor={`${id}-${option.value}`} className="text-sm font-normal">
                    {option.label}
                  </FieldLabel>
                </Field>
              ))}
            </FieldGroup>
          );
        }}
      />
      <FieldError>{error}</FieldError>
    </FieldSet>
  );
}
