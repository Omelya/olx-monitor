"use client";

import { useId, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldContent, FieldDescription, FieldLabel } from "@/components/ui/field";

import { fieldErrorMessage } from "./field-error-message";

/**
 * Один прапорець (значення поля — `boolean`), під'єднаний до `react-hook-form`.
 *
 * Через `Controller`, а не `register`: Base UI Checkbox — це не `<input>`, він
 * повідомляє про зміну через `onCheckedChange`.
 *
 * ⚠️ Підпис і пояснення загорнуті у `FieldContent` — і лише коли пояснення
 * справді є. Без обгортки горизонтальний `Field` робить підпис `flex-auto`
 * (див. `fieldVariants` у `ui/field.tsx`), і пояснення відлітає до правого
 * краю рядка, відірване від свого прапорця: у трьох прапорцях поспіль
 * прочитати, що до чого стосується, стає неможливо.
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
      {description ? (
        <FieldContent>
          <FieldLabel htmlFor={id} className="text-sm font-normal">
            {label}
          </FieldLabel>
          <FieldDescription id={descriptionId}>{description}</FieldDescription>
        </FieldContent>
      ) : (
        <FieldLabel htmlFor={id} className="text-sm font-normal">
          {label}
        </FieldLabel>
      )}
    </Field>
  );
}
