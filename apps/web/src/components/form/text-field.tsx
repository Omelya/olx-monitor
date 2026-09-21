"use client";

import { useId, type ComponentProps, type ReactNode } from "react";
import { useFormContext } from "react-hook-form";

import { Field, FieldDescription, FieldError } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

import { FieldLabelWithHint } from "./field-label-hint";
import { fieldErrorMessage } from "./field-error-message";

/**
 * Текстове поле, під'єднане до `react-hook-form` через контекст форми.
 *
 * Обгортка існує заради двох речей, які інакше довелося б повторювати в
 * кожному з десятка полів: зв'язки `label` ↔ `input` ↔ `aria-describedby`
 * і однакового вигляду помилки.
 *
 * Висота `h-10` на мобільному — щоб у поле можна було влучити пальцем;
 * на десктопі повертаємось до компактної шкали shadcn.
 */
export function TextField({
  name,
  label,
  description,
  hint,
  className,
  ...inputProps
}: Omit<ComponentProps<typeof Input>, "name"> & {
  name: string;
  label: string;
  description?: ReactNode;
  /** Довге пояснення під значком «ⓘ» біля підпису (`FieldLabelWithHint`). */
  hint?: ReactNode;
}) {
  const { register, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();
  const descriptionId = `${id}-description`;
  const errorId = `${id}-error`;

  return (
    <Field data-invalid={error ? true : undefined}>
      <FieldLabelWithHint htmlFor={id} label={label} hint={hint} />
      <Input
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={
          [description ? descriptionId : null, error ? errorId : null].filter(Boolean).join(" ") ||
          undefined
        }
        className={cn("h-10 md:h-9", className)}
        {...inputProps}
        {...register(name)}
      />
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{error}</FieldError>
    </Field>
  );
}
