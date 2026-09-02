"use client";

import { useEffect, useRef, useState } from "react";
import { useFormContext } from "react-hook-form";

import { CheckboxField } from "@/components/form/checkbox-field";
import { MultiSelectField } from "@/components/form/multi-select-field";
import { SelectField } from "@/components/form/select-field";
import { TextField } from "@/components/form/text-field";
import { InfoNote } from "@/components/info-note";
import {
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "@/components/ui/accordion";
import { FieldGroup } from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import type { CategoryFilterRead, FilterParams, FilterWarning } from "@/lib/api/types";
import {
  applyExtraParam,
  baseFilterName,
  extrasFromParams,
  filterLabel,
  isCategoryParamKey,
  isMultiple,
  rangeFromKey,
  rangeToKey,
  valueLabel,
  type ExtraValues,
} from "@/lib/filters/category-params";
import type { FilterFormInput } from "@/lib/validation/filter";

/**
 * Секція «Додаткові фільтри» — поля, які має саме обрана категорія.
 *
 * Набір полів приходить із `/dictionaries/categories/{id}/filters` і
 * перебудовується при кожній зміні категорії. Категорія без додаткових
 * фільтрів — **нормальний стан**: секція просто не показується (а не показує
 * «нічого не знайдено»), бо у частини категорій фільтрів немає взагалі.
 *
 * ## Що відбувається при зміні категорії
 *
 * Людина обрала будинки, задала площу, потім перемкнулася на авто. Площі там
 * немає, і зберігати цей ключ не можна: OLX на фільтр із чужої категорії
 * відповідає **400** (`Dynamic filters not applicable for category N`) — тобто
 * мовчки лишений ключ ламає фільтр цілком, а не звужує його «трохи не туди».
 *
 * З трьох можливих поведінок (прибрати мовчки / прибрати з підказкою /
 * попередити й не дати зберегти) обрано **прибрати з підказкою**:
 *
 * * *попередити* — це діалог посеред редагування заради речі, у якій вибору
 *   насправді немає: чужий ключ однаково не має права поїхати в OLX;
 * * *мовчки* — це та сама тиха відмова, проти якої вся ця хвиля задач: людина
 *   не дізналася б, що фільтр, який вона задавала, зник;
 * * *з підказкою* — форма показує рівно те, що збережеться, і одним рядком
 *   каже, що саме прибрала. Передбачуваність тут важливіша за розумність:
 *   ніяких «а ми вам збережемо про всяк випадок».
 *
 * Фільтр, який є **в обох** категоріях (загальна площа є і в будинках, і в
 * квартирах), значення зберігає: прибираємо саме несумісне, а не все підряд.
 *
 * Поки довідник нової категорії їде, значення лежать «у кишені» (`pending`), а
 * не в формі: набір полів ще невідомий, і надіслати їх у цю мить означало б
 * зберегти фільтр із параметром чужої категорії. Якщо довідник так і не
 * приїхав, вони не повертаються — так само з тієї ж причини.
 */
export function CategoryFilterFields({
  categoryId,
  filters,
  isLoading,
  error,
  initialParams,
  warnings = [],
}: {
  /** Поточне значення поля «Категорія», рядком — як його тримає форма. */
  categoryId: string;
  /** Фільтри категорії, вже без тих, що форма показує власними полями. */
  filters: readonly CategoryFilterRead[];
  isLoading: boolean;
  error: string | null;
  /** Параметри збереженого фільтра — щоб при відкритті підставити його значення. */
  initialParams: FilterParams | undefined;
  /**
   * Значення, яких OLX уже не має (`FilterRead.warnings`). Потрібні саме тут:
   * у `filter.values` їх немає, тож без них контрол показав би сире значення
   * замість назви — і людина побачила б `solid_fuel` замість «Твердопаливне».
   */
  warnings?: readonly FilterWarning[];
}) {
  const { setValue, getValues } = useFormContext<FilterFormInput>();

  // Категорія, під яку вже побудовані поля. `null` — ще жодного разу.
  const builtFor = useRef<string | null>(null);
  // Категорія, для якої значення вже зняті з форми й відкладені в `pending`.
  const takenFor = useRef<string | null>(null);
  // Значення, які чекають на довідник нової категорії: сумісні повернуться в
  // поля, несумісні підуть у підказку.
  const pending = useRef<Record<string, unknown>>({});
  // Опис фільтрів попередньої категорії — з нього беруться назви для підказки
  // про прибрані поля. Після перебудови вони вже нізвідки не візьмуться.
  const previousFilters = useRef<readonly CategoryFilterRead[]>([]);
  const [dropped, setDropped] = useState<string[]>([]);

  useEffect(() => {
    if (builtFor.current === categoryId) {
      return;
    }

    if (takenFor.current !== categoryId) {
      // Джерело значень для нових полів: те, що людина вже ввела, а на першому
      // проході — збережений фільтр.
      const taken =
        builtFor.current === null ? { ...(initialParams ?? {}) } : toParams(getValues("extras"));
      // Порожньо буває, коли категорію перемкнули двічі поспіль, поки їхав
      // довідник: значення зняті попередньою зміною і чекають далі — інакше
      // друге перемикання тихо з'їдало б їх разом із підказкою.
      if (Object.keys(taken).length > 0 || builtFor.current === null) {
        pending.current = taken;
      }
      if (Object.keys(getValues("extras") ?? {}).length > 0) {
        setValue("extras", {}, { shouldDirty: true });
      }
      takenFor.current = categoryId;
    }

    if (isLoading) {
      return;
    }

    const previousParams = pending.current;
    if (error !== null) {
      // Довідник не приїхав — набору полів не знаємо, отже й повернути значення
      // нікуди. `builtFor` навмисно не позначаємо: якщо довідник з'явиться,
      // поля побудуються.
      setDropped(droppedLabels(previousParams, new Set(), previousFilters.current));
      return;
    }

    const next = extrasFromParams(previousParams as FilterParams, filters);
    setDropped(droppedLabels(previousParams, new Set(Object.keys(next)), previousFilters.current));
    setValue("extras", next, { shouldDirty: builtFor.current !== null });

    builtFor.current = categoryId;
    previousFilters.current = filters;
    // `getValues`/`setValue` стабільні між рендерами, а `initialParams` —
    // проп сторінки, який змінюється лише разом із самим фільтром.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [categoryId, filters, isLoading, error]);

  if (categoryId === "") {
    // Категорії немає — немає й полів: набір визначає саме вона. Але мовчазна
    // порожнеча виглядала б як «тут нічого не буває», тому кажемо, чого бракує.
    // Прибрані фільтри, якщо категорію щойно очистили, теж треба назвати.
    return (
      <>
        <DroppedNote labels={dropped} />
        <InfoNote>
          Оберіть категорію — і тут з&apos;являться її власні фільтри: марка, стан, обсяг двигуна
          тощо. У кожної категорії вони свої.
        </InfoNote>
      </>
    );
  }

  if (isLoading) {
    return (
      <AccordionItem value="category-extras">
        <AccordionTrigger summary="дивимося, які поля має ця категорія…">
          Фільтри категорії
        </AccordionTrigger>
        <AccordionContent>
          <p className="text-muted-foreground flex items-center gap-2 text-sm">
            <Spinner aria-hidden />
            Дивимося, які поля має ця категорія…
          </p>
        </AccordionContent>
      </AccordionItem>
    );
  }

  if (error !== null) {
    return (
      <>
        <DroppedNote labels={dropped} />
        <InfoNote>
          {error} Додаткові поля цієї категорії (площа, рік випуску тощо) зараз недоступні — решта
          фільтра працює як завжди.
        </InfoNote>
      </>
    );
  }

  if (filters.length === 0) {
    // Не «нічого не знайдено»: у частини категорій додаткових фільтрів немає
    // взагалі, і порожня секція розповідала б про це як про проблему.
    return <DroppedNote labels={dropped} />;
  }

  return (
    <AccordionItem value="category-extras">
      <AccordionTrigger
        summary={`${filters.length} ${pluralFields(filters.length)} саме цієї категорії`}
      >
        Фільтри категорії
      </AccordionTrigger>
      <AccordionContent>
        <DroppedNote labels={dropped} />
        <FieldGroup>
          {filters.map((filter) => (
            <CategoryFilterControl
              key={filter.name}
              filter={filter}
              goneValues={goneValuesOf(warnings, filter.name)}
            />
          ))}
        </FieldGroup>
      </AccordionContent>
    </AccordionItem>
  );
}

/** «поле» / «поля» / «полів» — щоб підпис групи читався як речення. */
function pluralFields(count: number): string {
  const tens = count % 100;
  const ones = count % 10;
  if (tens >= 11 && tens <= 14) {
    return "полів";
  }
  if (ones === 1) {
    return "поле";
  }
  if (ones >= 2 && ones <= 4) {
    return "поля";
  }
  return "полів";
}

function DroppedNote({ labels }: { labels: readonly string[] }) {
  if (labels.length === 0) {
    return null;
  }
  return (
    <InfoNote>
      У новій категорії немає таких фільтрів, тому їх прибрано: {labels.join(", ")}. OLX відхиляє
      фільтр із параметром чужої категорії, тож лишити їх «про всяк випадок» не можна.
    </InfoNote>
  );
}

/** Зниклі значення одного фільтра: `значення → українська назва`. */
function goneValuesOf(
  warnings: readonly FilterWarning[],
  name: string,
): ReadonlyMap<string, string> {
  return new Map(
    warnings
      .filter((warning) => baseFilterName(warning.param) === name)
      .map((warning) => [warning.value, warning.value_label ?? warning.value]),
  );
}

/** Один фільтр → контрол за його `kind`. */
function CategoryFilterControl({
  filter,
  goneValues,
}: {
  filter: CategoryFilterRead;
  /** Значення цього фільтра, яких OLX уже не має: `значення → назва`. */
  goneValues: ReadonlyMap<string, string>;
}) {
  const label = filterLabel(filter);
  const unit = filter.unit ? `, ${filter.unit}` : "";
  const hints = filter.suggested_ranges ?? [];
  // Зникле значення лишається в полі як варіант — інакше контрол показував би
  // сире `solid_fuel` (у `options` його немає, і підписати його нічим), а то й
  // мовчки з'їдав би вибір людини. Підпис дає бекенд (`warnings[].value_label`):
  // у довіднику категорії цього значення вже немає.
  const goneOptions = [...goneValues].map(([value, name]) => ({
    value,
    label: `${name} — OLX більше не має`,
  }));

  switch (filter.kind) {
    case "range":
      return (
        <div className="grid gap-5 sm:grid-cols-2">
          <TextField
            name={`extras.${rangeFromKey(filter.name)}`}
            label={`${label} від${unit}`}
            inputMode="decimal"
            placeholder={hints.length > 0 ? String(hints[0]) : undefined}
          />
          <TextField
            name={`extras.${rangeToKey(filter.name)}`}
            label={`${label} до${unit}`}
            inputMode="decimal"
            placeholder={hints.length > 0 ? String(hints[hints.length - 1]) : undefined}
          />
        </div>
      );

    case "select":
    case "multiselect": {
      const options = [
        ...(filter.values ?? []).map((value) => ({
          value: value.value,
          label: valueLabel(value),
        })),
        ...goneOptions,
      ];

      // Арність бере з `multiple`, а не з `kind`: `filter_enum_state` OLX
      // типізує як `select`, але масив із нього приймає (§3.5.3). Тому
      // «марка телефону» (`select` з `multiple: true`) — це мультиселект, а
      // не випадний список на одне значення.
      if (isMultiple(filter)) {
        return (
          <MultiSelectField
            name={`extras.${filter.name}`}
            label={`${label}${unit}`}
            placeholder="будь-яке"
            description="Кілька значень — це «або»: підійде оголошення хоча б з одним."
            options={options}
          />
        );
      }

      return (
        <SelectField
          name={`extras.${filter.name}`}
          label={`${label}${unit}`}
          placeholder="будь-яке"
          asList
          options={[{ value: "", label: "будь-яке" }, ...options]}
        />
      );
    }

    case "bool":
      return <CheckboxField name={`extras.${filter.name}`} label={label} />;

    case "text":
      return <TextField name={`extras.${filter.name}`} label={`${label}${unit}`} />;
  }
}

/** Значення полів → об'єкт у формі `params`: так їх читає `extrasFromParams`. */
function toParams(extras: ExtraValues | undefined): Record<string, unknown> {
  const params: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(extras ?? {})) {
    applyExtraParam(params, key, value);
  }
  return params;
}

/** Назви фільтрів, значення яких зникають разом зі зміною категорії. */
function droppedLabels(
  previousParams: Record<string, unknown>,
  keptKeys: ReadonlySet<string>,
  previousFilters: readonly CategoryFilterRead[],
): string[] {
  const labels = new Map<string, string>();
  for (const [key, value] of Object.entries(previousParams)) {
    if (!isCategoryParamKey(key) || keptKeys.has(key) || value === null || value === undefined) {
      continue;
    }
    const name = baseFilterName(key);
    const known = previousFilters.find((filter) => filter.name === name);
    labels.set(name, known ? filterLabel(known) : name);
  }
  return [...labels.values()];
}
