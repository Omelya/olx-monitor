"use client";

import { useId, type ComponentProps, type ReactNode } from "react";
import { useFormContext } from "react-hook-form";

import { Field, FieldDescription, FieldError } from "@/components/ui/field";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

import { FieldLabelWithHint } from "./field-label-hint";
import { fieldErrorMessage } from "./field-error-message";

/**
 * Багаторядкове поле — той самий контракт, що й у `TextField`, але для
 * списків «одне значення на рядок».
 *
 * Окремий компонент, а не пропс до `TextField`: `<input>` і `<textarea>` — це
 * різні елементи з різними атрибутами, і об'єднати їх можна лише через union
 * пропсів, який читається гірше, ніж два файли по тридцять рядків.
 *
 * Висота росте разом із вмістом (`field-sizing-content` у самій `Textarea`),
 * тому явного `rows` тут немає: поле з двома словами не займає піваркуша.
 */
export function TextareaField({
  name,
  label,
  description,
  hint,
  className,
  ...textareaProps
}: Omit<ComponentProps<typeof Textarea>, "name"> & {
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
      <Textarea
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={
          [description ? descriptionId : null, error ? errorId : null].filter(Boolean).join(" ") ||
          undefined
        }
        className={cn("min-h-20", className)}
        {...textareaProps}
        {...register(name)}
      />
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{error}</FieldError>
    </Field>
  );
}
