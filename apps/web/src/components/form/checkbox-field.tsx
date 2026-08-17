"use client";

import { useId, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";

import { fieldErrorMessage } from "./field-error-message";

/**
 * Один прапорець (значення поля — `boolean`), під'єднаний до `react-hook-form`.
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
