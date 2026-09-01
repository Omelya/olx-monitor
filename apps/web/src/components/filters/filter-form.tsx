"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { Controller, FormProvider, useForm, useWatch } from "react-hook-form";
import { toast } from "sonner";

import { ButtonLink } from "@/components/button-link";
import { CategoryField } from "@/components/filters/category-field";
import { CategoryFilterFields } from "@/components/filters/category-filter-fields";
import { FilterWarnings } from "@/components/filters/filter-warnings";
import { LocationFields } from "@/components/filters/location-fields";
import { FormAlert } from "@/components/form-alert";
import { MultiSelectField } from "@/components/form/multi-select-field";
import { SelectField } from "@/components/form/select-field";
import { TextField } from "@/components/form/text-field";
import { TextareaField } from "@/components/form/textarea-field";
import { InfoNote } from "@/components/info-note";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLegend,
  FieldSet,
  FieldTitle,
} from "@/components/ui/field";
import { Spinner } from "@/components/ui/spinner";
import { Switch } from "@/components/ui/switch";
import type { FilterRead, FilterWarning } from "@/lib/api/types";
import { useCategoryFilters } from "@/lib/dictionaries/client";
import {
  baseFilterName,
  clearedExtras,
  isCategoryParamKey,
  paramKeysOfAll,
  visibleCategoryFilters,
} from "@/lib/filters/category-params";
import { createFilterAction, updateFilterAction } from "@/lib/filters/actions";
import { paramsToFormFields, readOnlyParamLabels } from "@/lib/filters/params";
import { FILTERS_ROUTE, LOGIN_ROUTE } from "@/lib/routes";
import { formatDecimal } from "@/lib/validation/decimal";
import {
  CHECK_INTERVAL_OPTIONS,
  CURRENCIES,
  filterFormSchema,
  formatExcludeWords,
  ITEM_STATES,
  MAX_EXCLUDE_WORDS,
  OWNER_TYPES,
  type FilterFormInput,
  type FilterFormValues,
} from "@/lib/validation/filter";

const DEFAULT_CHECK_INTERVAL = "300";

const CURRENCY_OPTIONS = [
  { value: "", label: "будь-яка" },
  ...CURRENCIES.map((currency) => ({ value: currency, label: currency })),
];

const STATE_LABELS: Record<(typeof ITEM_STATES)[number], string> = {
  new: "нові",
  used: "вживані",
};
const STATE_OPTIONS = ITEM_STATES.map((state) => ({ value: state, label: STATE_LABELS[state] }));

const OWNER_TYPE_LABELS: Record<(typeof OWNER_TYPES)[number], string> = {
  private: "приватні",
  business: "магазини",
};
const OWNER_TYPE_OPTIONS = [
  { value: "", label: "будь-хто" },
  ...OWNER_TYPES.map((ownerType) => ({ value: ownerType, label: OWNER_TYPE_LABELS[ownerType] })),
];

const INTERVAL_OPTIONS = CHECK_INTERVAL_OPTIONS.map(({ value, label }) => ({
  value: String(value),
  label,
}));

const FORM_FIELDS = [
  "name",
  "query",
  "exclude_words",
  "category_id",
  "region_id",
  "city_id",
  "district_id",
  "distance",
  "price_from",
  "price_to",
  "currency",
  "price_drop_min_percent",
  "price_drop_min_amount",
  "state",
  "owner_type",
  "check_interval_seconds",
  "is_active",
] as const;

type FormField = (typeof FORM_FIELDS)[number];

function isFormField(value: string): value is FormField {
  return (FORM_FIELDS as readonly string[]).includes(value);
}

/**
 * Поле форми, до якого належить помилка бекенду.
 *
 * Категорійні фільтри бекенд адресує сирим ім'ям OLX
 * (`params.filter_enum_heating` → після `mapFieldErrors` просто
 * `filter_enum_heating`), а у формі вони живуть у `extras`. Без цього перекладу
 * помилка «невідоме значення» осідала б угорі форми, а не під самим полем.
 *
 * ⚠️ Перекладаємо лише ті ключі, які секція **справді показує** (`shown`).
 * Ключ, якого серед її полів немає, буває двох видів, і обидва реальні:
 * індексована форма від іншого клієнта (`filter_enum_heating[0]` —
 * `app/olx/params.py::_indexed` генерує саме її, і бекенд віддає помилку рівно
 * з таким ключем) та фільтр, поля для якого немає, бо довідник категорії не
 * приїхав. Для них `extras.<ключ>` — шлях у нікуди: `setError` розбирає його
 * так само, як імена своїх полів, і `[0]` для нього — індекс масиву, тож
 * повідомлення лягло б у `errors.extras.filter_enum_heating[0]`, якого не читає
 * жодне поле. Помилка зникла б з екрана взагалі — тиха відмова замість
 * підказки. Тому такі ключі повертають `null` і їдуть у банер угорі: банер
 * гірший за підпис під полем, але незрівнянно кращий за тишу.
 */
function toFormPath(
  field: string,
  shown: ReadonlySet<string>,
): `extras.${string}` | FormField | null {
  if (isFormField(field)) {
    return field;
  }
  return shown.has(field) ? `extras.${field}` : null;
}

/** `"1602"` → `1602`; порожнє поле чи сміття → `null` («категорію ще не обрано»). */
function toCategoryId(value: string): number | null {
  const parsed = Number(value);
  return value !== "" && Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

/**
 * Форма створення й редагування фільтра.
 *
 * Один компонент на обидва режими: поля однакові, різниця лише в тому, яка
 * дія викликається і куди ведемо після успіху.
 *
 * Категорія та каскад «область → місто → район» — це селекти з пошуком, які
 * беруть дані з наших `/api/dictionaries/*` (див. `lib/dictionaries/`). Напряму
 * з браузера в OLX ходити не можна: заважає і CORS, і WAF
 * (`docs/olx-api/README.md`, §2.1), тому дані йдуть через бекенд.
 *
 * Самі поля живуть у `category-field.tsx` і `location-fields.tsx`: у них є
 * власний стан (завантаження довідників, залежність міста від області), і в
 * формі йому робити нічого.
 *
 * **Додаткові фільтри категорії** (`category-filter-fields.tsx`) — єдина
 * частина форми зі змінним набором полів: житлова площа в будинках, рік і
 * пробіг в авто. Довідник для них береться тут, а не всередині секції, бо від
 * нього залежить не лише рендер: ключі, які секція редагує, більше не
 * потрапляють у примітку «параметри, яких немає у формі».
 */
export function FilterForm({ filter }: { filter?: FilterRead }) {
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);
  const isEdit = filter !== undefined;

  const form = useForm<FilterFormInput, unknown, FilterFormValues>({
    resolver: zodResolver(filterFormSchema),
    defaultValues: {
      name: filter?.name ?? "",
      ...paramsToFormFields(filter?.params),
      // Не з `params`: виключні слова — наш фільтр, і в параметрах пошуку OLX
      // їх немає й бути не може (див. `apps/api/app/models/filter.py`).
      exclude_words: formatExcludeWords(filter?.exclude_words),
      // Так само не з `params`: порогів зниження ціни в API OLX немає, це
      // наше налаштування сповіщення. Порожнє поле означає «як у всіх».
      price_drop_min_percent: formatDecimal(filter?.price_drop_min_percent),
      price_drop_min_amount: formatDecimal(filter?.price_drop_min_amount),
      check_interval_seconds: String(filter?.check_interval_seconds ?? DEFAULT_CHECK_INTERVAL),
      is_active: filter?.is_active ?? true,
      // Заповнює секція додаткових фільтрів, коли приїде довідник категорії.
      extras: {},
    },
  });

  // Довідник фільтрів категорії живе тут, а не всередині секції: від нього
  // залежить і те, які ключі форма редагує, а отже — і примітка про решту.
  const categoryValue = useWatch({ control: form.control, name: "category_id" }) ?? "";
  const categoryFilters = useCategoryFilters(toCategoryId(categoryValue));
  const shownFilters = useMemo(
    () => visibleCategoryFilters(categoryFilters.items),
    [categoryFilters.items],
  );
  const managedKeys = useMemo(() => new Set(paramKeysOfAll(shownFilters)), [shownFilters]);

  // Зміна категорії прибирає категорійні ключі старої (див. `lib/filters/params.ts`),
  // тому обіцяти, що вони «збережуться без змін», більше не можна.
  const categoryKept = categoryValue === String(filter?.params?.category_id ?? "");
  const preservedParams = readOnlyParamLabels(
    filter?.params,
    (key) => managedKeys.has(key) || (!categoryKept && isCategoryParamKey(key)),
  );

  // Попередження показуємо лише поки категорія та сама: у чужій категорії поля
  // для цього фільтра немає, а `params` старої категорії форма й так прибирає
  // (див. `preservedParams` вище) — врізка про значення, якого вже не буде,
  // говорила б про неіснуючу проблему.
  const warnings = categoryKept ? (filter?.warnings ?? []) : [];

  /** «Прибрати умову» — чистить поле форми, а не `params` на бекенді. */
  const clearWarned = (warning: FilterWarning) => {
    const known = shownFilters.find((item) => item.name === baseFilterName(warning.param));
    if (known === undefined) {
      return;
    }
    for (const [key, value] of Object.entries(clearedExtras(known))) {
      form.setValue(`extras.${key}`, value, { shouldDirty: true });
    }
  };

  const submit = async () => {
    setFormError(null);
    // У дію їдуть сирі значення форми: вона валідує їх тією самою zod-схемою
    // ще раз, уже на сервері.
    const values = form.getValues();
    const result = isEdit
      ? await updateFilterAction(filter.id, values)
      : await createFilterAction(values);

    if (result.ok) {
      toast.success(isEdit ? "Зміни збережено" : `Фільтр «${result.filter.name}» створено`);
      router.push(FILTERS_ROUTE);
      router.refresh();
      return;
    }

    if (result.code === "unauthorized") {
      router.replace(`${LOGIN_ROUTE}?reason=expired`);
      return;
    }

    // Ключі, які секція додаткових фільтрів зараз показує власними полями —
    // тільки під ними помилку видно.
    const shownExtras = new Set(Object.keys(form.getValues("extras") ?? {}));
    let anchored = false;
    for (const [field, message] of Object.entries(result.fieldErrors)) {
      const path = toFormPath(field, shownExtras);
      if (path !== null) {
        form.setError(path, { message });
        anchored = true;
      }
    }
    setFormError(anchored ? null : result.message);
  };

  const { isSubmitting } = form.formState;

  return (
    <FormProvider {...form}>
      <form onSubmit={form.handleSubmit(submit)} noValidate className="space-y-8">
        <FormAlert message={formError} />

        <FieldGroup>
          <TextField
            name="name"
            label="Назва фільтра"
            autoFocus={!isEdit}
            placeholder="iPhone 15 у Києві до 20 000"
            description="Тільки для вас — за нею ви впізнаєте фільтр у списку."
          />
        </FieldGroup>

        <FieldSet>
          <FieldLegend>Що шукаємо</FieldLegend>
          <FieldGroup>
            <TextField
              name="query"
              label="Пошуковий запит"
              placeholder="iphone 15 pro"
              description="Те саме, що ви вписали б у рядок пошуку на OLX."
            />

            <TextareaField
              name="exclude_words"
              label="Виключити оголошення зі словами"
              placeholder={"на запчастини\nне робочий\nрозбитий"}
              spellCheck={false}
              description={
                <>
                  Одне слово або фраза на рядок, до {MAX_EXCLUDE_WORDS}. Оголошення, у назві чи
                  описі якого зустрінеться будь-яке з них, ви не отримаєте. Збіг — за цілим словом:
                  «ігри» не зачепить «тигри». Словоформи не розкриваються — «ігор» треба вписати
                  окремим рядком.
                </>
              }
            />

            <CategoryField />
            <LocationFields />
          </FieldGroup>
        </FieldSet>

        <FieldSet>
          <FieldLegend>Ціна</FieldLegend>
          <FieldGroup>
            <div className="grid gap-5 sm:grid-cols-2">
              <TextField name="price_from" label="Від" inputMode="decimal" placeholder="5000" />
              <TextField name="price_to" label="До" inputMode="decimal" placeholder="20000" />
            </div>
            <SelectField
              name="currency"
              label="Валюта"
              options={CURRENCY_OPTIONS}
              placeholder="будь-яка"
            />
          </FieldGroup>
        </FieldSet>

        <FieldSet>
          <FieldLegend>Коли писати про зниження ціни</FieldLegend>
          <FieldGroup>
            <div className="grid gap-5 sm:grid-cols-2">
              <TextField
                name="price_drop_min_percent"
                label="Від, %"
                inputMode="decimal"
                placeholder="5"
                description="Порожнє — як у всіх (5 %)."
              />
              <TextField
                name="price_drop_min_amount"
                label="Або від, грошей"
                inputMode="decimal"
                placeholder="500"
                description="Порожнє — як у всіх (500)."
              />
            </div>
            <p className="text-muted-foreground text-xs leading-relaxed">
              Спрацьовує <strong>будь-який</strong> із двох порогів: 5 % ловить дешеві товари, де
              гривні мало важать, а 500 ₴ — дорогі, де мало важать відсотки. Щоб отримувати лише
              великі знижки, підніміть обидва. Поріг у грошах рахується у валюті оголошення — курсів
              ми не перераховуємо.
            </p>
          </FieldGroup>
        </FieldSet>

        <FieldSet>
          <FieldLegend>Стан і продавець</FieldLegend>
          <FieldGroup>
            <MultiSelectField
              name="state"
              label="Стан товару"
              options={STATE_OPTIONS}
              placeholder="будь-який"
              description="Нічого не обрано — без обмеження за станом."
            />
            <SelectField
              name="owner_type"
              label="Тип продавця"
              options={OWNER_TYPE_OPTIONS}
              placeholder="будь-хто"
            />
          </FieldGroup>
        </FieldSet>

        <FilterWarnings warnings={warnings} filters={shownFilters} onClear={clearWarned} />

        <CategoryFilterFields
          categoryId={categoryValue}
          filters={shownFilters}
          isLoading={categoryFilters.isLoading}
          error={categoryFilters.error}
          initialParams={filter?.params}
          warnings={warnings}
        />

        <FieldSet>
          <FieldLegend>Перевірка</FieldLegend>
          <FieldGroup>
            <SelectField
              name="check_interval_seconds"
              label="Як часто перевіряти"
              options={INTERVAL_OPTIONS}
              description="Частіше ніж раз на 3 хвилини не можна — в OLX ходимо консервативно."
            />

            <Controller
              control={form.control}
              name="is_active"
              render={({ field }) => (
                <Field orientation="horizontal">
                  <FieldContent>
                    <FieldTitle>Фільтр увімкнено</FieldTitle>
                    <FieldDescription>
                      Вимкнений фільтр зберігається, але воркер його не перевіряє.
                    </FieldDescription>
                  </FieldContent>
                  <Switch
                    checked={Boolean(field.value)}
                    onCheckedChange={field.onChange}
                    onBlur={field.onBlur}
                    aria-label="Фільтр увімкнено"
                  />
                </Field>
              )}
            />
          </FieldGroup>
        </FieldSet>

        {preservedParams.length > 0 ? (
          <InfoNote>
            У цього фільтра є параметри, яких немає у формі ({preservedParams.join(", ")}). Вони
            збережуться без змін.
          </InfoNote>
        ) : null}

        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <ButtonLink variant="outline" size="lg" href={FILTERS_ROUTE}>
            Скасувати
          </ButtonLink>
          <Button type="submit" size="lg" disabled={isSubmitting}>
            {isSubmitting ? <Spinner aria-hidden /> : null}
            {isSubmitting ? "Зберігаємо…" : isEdit ? "Зберегти зміни" : "Створити фільтр"}
          </Button>
        </div>
      </form>
    </FormProvider>
  );
}
