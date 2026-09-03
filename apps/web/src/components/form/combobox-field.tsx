"use client";

import { useId, useState, type ReactNode } from "react";
import { Controller, useFormContext } from "react-hook-form";

import {
  Combobox,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxItem,
  ComboboxList,
} from "@/components/ui/combobox";
import { Field, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";

import { fieldErrorMessage } from "./field-error-message";

/**
 * Випадний список із пошуком, під'єднаний до `react-hook-form`.
 *
 * Створений під довідники OLX, а вони великі: 1917 міст у Львівській області і
 * 2202 категорії. Звідси три рішення.
 *
 * **Значення — рядок, а не число.** Так само, як у решті полів форми: `<input>`
 * і `<select>` віддають рядки, і схема валідації вже вміє перетворювати їх на
 * `number | null`. Порожній рядок = «не задано».
 *
 * **Показуємо не більше `MAX_VISIBLE` збігів.** Малювати дві тисячі рядків
 * немає сенсу ні для браузера, ні для людини: список довший за екран однаково
 * гортають пошуком. Коли збігів більше, під списком з'являється підказка.
 *
 * **Обране значення завжди має що показати.** Якщо в полі є id, якого немає в
 * списку, комбобокс показує `#268` замість порожнечі. Це не заглушка на
 * випадок «раптом»: саме так виглядає редагування збереженого фільтра, поки
 * довідник їде.
 *
 * Помилку завантаження компонент **не** обробляє — це справа того, хто його
 * використовує: там, де довідник не приїхав, замість комбобокса показується
 * поле для ручного введення id (`components/filters/location-fields.tsx`).
 */

export interface ComboboxOption {
  /** Значення поля форми: id рядком. */
  value: string;
  label: string;
  /** Контекст під назвою (шлях у дереві категорій). Бере участь у пошуку. */
  hint?: string;
}

/** Скільки збігів малюємо. 100 — це вже більше, ніж хтось прогортає. */
const MAX_VISIBLE = 100;

/** Пошук по назві **і** по підказці — інакше «Електроніка» не знайде своїх нащадків. */
function matches(option: ComboboxOption, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (needle === "") {
    return true;
  }
  return `${option.label} ${option.hint ?? ""}`.toLowerCase().includes(needle);
}

export function ComboboxField({
  name,
  label,
  options,
  placeholder,
  description,
  disabled = false,
  isLoading = false,
}: {
  name: string;
  label: string;
  options: readonly ComboboxOption[];
  placeholder?: string;
  description?: ReactNode;
  disabled?: boolean;
  isLoading?: boolean;
}) {
  const { control, formState } = useFormContext();
  const error = fieldErrorMessage(formState.errors, name);
  const id = useId();
  const descriptionId = `${id}-description`;
  const errorId = `${id}-error`;

  // Фільтрує сам `Combobox` — ми лише повторюємо його підрахунок, щоб знати,
  // чи є що ховати за межею `MAX_VISIBLE`. Інакше підказка «показано перші
  // 100 з 2202» світилася б і тоді, коли збігів насправді два.
  //
  // Текст інпута контрольований (`inputValue`), а не власний стан компонента,
  // рівно заради поведінки при повторному відкритті — див. `openList` нижче.
  const [query, setQuery] = useState("");
  // Чи відкритий список. Потрібне не для вигляду, а щоб знати, чий текст зараз
  // головний: поки список відкритий — те, що набирає людина (`query`); коли
  // закритий — назва обраного, узята з самого значення поля.
  const [open, setOpen] = useState(false);
  const matchedCount = options.filter((option) => matches(option, query)).length;

  /**
   * Повторне відкриття списку показує **весь** довідник, а не самі лише збіги
   * з назвою вже обраного.
   *
   * Після вибору в інпуті лишається назва обраного варіанта — і поки вона там
   * лежить, вона ж працює запитом. Тому людина, яка обрала «Ноутбуки» і клікнула
   * в поле ще раз (щоб передумати), бачила список, відфільтрований по слову
   * «Ноутбуки»: свого вибору серед сусідів у ньому немає, і виглядало це так,
   * ніби комбобокс забув вибір і показує щось випадкове.
   *
   * Тож на відкриття чистимо запит, лишаючи `value` недоторканим: список повний,
   * обране стоїть першим рядком і з галочкою (див. `items` нижче), а перша ж
   * літера звужує пошук як раніше.
   *
   * ⚠️ На закриття текст **не** повертає сам `Combobox`: поки `inputValue`
   * контрольований, він показує рівно те, що ми передали. Тому закритий інпут
   * малюємо з `selected`, а не з `query` (див. `inputValue` нижче). Інакше
   * значення, скинуте ззовні — а саме так каскад чистить місто при зміні
   * області (`filters/location-fields.tsx`), — лишалося б у полі текстом:
   * форма вже без міста, а людина досі бачить «Київ».
   */
  const openList = (next: boolean) => {
    setOpen(next);
    if (next) {
      setQuery("");
    }
  };

  return (
    <Field data-invalid={error ? true : undefined}>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <Controller
        control={control}
        name={name}
        render={({ field }) => {
          const current = String(field.value ?? "");
          const selected = resolveSelected(options, current);
          // Обране завжди йде першим рядком, а не там, де стоїть за абеткою.
          //
          // Причина — `limit={MAX_VISIBLE}`: із порожнім запитом малюється лише
          // перша сотня з двох з половиною тисяч категорій, і обране, якщо воно
          // десь на «Ф», у ці сто не потрапляло. Людина відкривала список,
          // галочки не бачила й не мала як зрозуміти, що саме зараз обрано.
          //
          // Заразом це покриває випадок, коли обраного немає в `options` узагалі
          // (категорію прибрали з довідника, а у фільтрі вона лишилася):
          // `resolveSelected` віддає синтетичний `#42`, і без цього рядка
          // `Combobox` не мав би що показати в інпуті.
          //
          // Дублікат прибираємо явно — інакше обране малювалося б двічі: зверху
          // і на своєму місці за абеткою.
          const items = selected
            ? [selected, ...options.filter((option) => option.value !== selected.value)]
            : options;

          return (
            <Combobox
              items={items}
              value={selected}
              onValueChange={(option: ComboboxOption | null) => field.onChange(option?.value ?? "")}
              isItemEqualToValue={(a: ComboboxOption, b: ComboboxOption) => a.value === b.value}
              filter={matches}
              limit={MAX_VISIBLE}
              inputValue={open ? query : (selected?.label ?? "")}
              onInputValueChange={setQuery}
              onOpenChange={openList}
              disabled={disabled || isLoading}
            >
              <ComboboxInput
                id={id}
                ref={field.ref}
                onBlur={field.onBlur}
                placeholder={isLoading ? "Завантажуємо…" : placeholder}
                disabled={disabled || isLoading}
                showClear={selected !== null}
                aria-invalid={error ? true : undefined}
                aria-describedby={
                  [description ? descriptionId : null, error ? errorId : null]
                    .filter(Boolean)
                    .join(" ") || undefined
                }
                className="h-10 w-full md:h-9"
              />
              <ComboboxContent>
                <ComboboxEmpty>Нічого не знайдено</ComboboxEmpty>
                <ComboboxList>
                  {(option: ComboboxOption) => (
                    <ComboboxItem key={option.value} value={option}>
                      <span className="flex min-w-0 flex-col">
                        <span className="truncate">{option.label}</span>
                        {option.hint ? (
                          <span className="text-muted-foreground truncate text-xs">
                            {option.hint}
                          </span>
                        ) : null}
                      </span>
                    </ComboboxItem>
                  )}
                </ComboboxList>
                {matchedCount > MAX_VISIBLE ? (
                  <p className="text-muted-foreground border-t px-3 py-2 text-xs">
                    Показано перші {MAX_VISIBLE} з {matchedCount} — уточніть запит.
                  </p>
                ) : null}
              </ComboboxContent>
            </Combobox>
          );
        }}
      />
      {description ? <FieldDescription id={descriptionId}>{description}</FieldDescription> : null}
      <FieldError id={errorId}>{error}</FieldError>
    </Field>
  );
}

/** Обраний варіант зі списку або «сирий id», якщо довідника ще (чи вже) немає. */
function resolveSelected(options: readonly ComboboxOption[], value: string): ComboboxOption | null {
  if (value === "") {
    return null;
  }
  return options.find((option) => option.value === value) ?? { value, label: `#${value}` };
}
