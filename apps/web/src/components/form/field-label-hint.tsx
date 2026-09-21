"use client";

import type { ReactNode } from "react";

import { FieldLabel } from "@/components/ui/field";
import { InfoHint } from "@/components/ui/tooltip";

/**
 * Підпис поля, поруч із яким може стояти значок «ⓘ» з довгим поясненням.
 *
 * ## Навіщо окремий компонент, а не `hint` усередині кожної обгортки
 *
 * Обгорток у `components/form` шість, і всі вони однаково склеюють
 * `label` ↔ `input` ↔ `aria-describedby`. Підпис із підказкою потрібен у
 * кількох із них, і написати його шість разів означало б шість шансів забути
 * `aria-label` на тригері або поставити значок усередину `<label>`, де він
 * став би частиною клікабельної області поля.
 *
 * ## 🔴 Чому підказка **поза** `<label>`
 *
 * Тригер підказки — це кнопка. Кнопка всередині `<label>` успадковує його
 * поведінку: клік по ній переводить фокус у поле, а на тач-екрані відкриття
 * підказки й фокус у полі стаються одночасно — клавіатура виїжджає й накриває
 * те, що людина щойно відкрила почитати. Тому `<label>` лишається рівно
 * навколо тексту, а значок стоїть сусідом у спільному рядку.
 *
 * ## Що сюди класти, а що в `description`
 *
 * `description` під полем — те, без чого поле не заповнити: формат, межа,
 * значення за замовчуванням. Воно коротке й тримається на екрані. Сюди йде
 * «чому саме так» і «що буде, якщо» — абзац, який читають один раз.
 */
export function FieldLabelWithHint({
  htmlFor,
  label,
  hint,
}: {
  htmlFor: string;
  label: string;
  /** Пояснення під значком. Без нього малюється звичайний підпис. */
  hint?: ReactNode;
}) {
  if (!hint) {
    return <FieldLabel htmlFor={htmlFor}>{label}</FieldLabel>;
  }

  return (
    <div className="flex items-center gap-1.5">
      <FieldLabel htmlFor={htmlFor}>{label}</FieldLabel>
      <InfoHint label={`${label}: докладніше`}>{hint}</InfoHint>
    </div>
  );
}
