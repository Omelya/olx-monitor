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
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "@/components/ui/accordion";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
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
  checkIntervalOptions,
  CURRENCIES,
  FALLBACK_MIN_CHECK_INTERVAL_SECONDS,
  formatExcludeWords,
  formatInterval,
  ITEM_STATES,
  makeFilterFormSchema,
  MAX_EXCLUDE_WORDS,
  OWNER_TYPES,
  type FilterFormInput,
  type FilterFormValues,
} from "@/lib/validation/filter";

/** Інтервал нового фільтра «за замовчуванням», поки людина не обрала свій. */
const PREFERRED_CHECK_INTERVAL = 300;

/**
 * Дефолт для нового фільтра: звичні 5 хвилин, а якщо полиця їх не дозволяє —
 * найчастіший із дозволених пресетів (на `free` це година).
 *
 * Береться саме з переліку пресетів, а не `Math.max(...)`: значення дефолту
 * має бути одним із пунктів випадайки, інакше `<select>` відкриється порожнім.
 */
function defaultCheckInterval(minCheckIntervalSeconds: number): number {
  const allowed = checkIntervalOptions(minCheckIntervalSeconds);
  return (
    allowed.find(({ value }) => value === PREFERRED_CHECK_INTERVAL)?.value ??
    allowed[0]?.value ??
    PREFERRED_CHECK_INTERVAL
  );
}

const CURRENCY_OPTIONS = [
  { value: "", label: "будь-яка" },
  ...CURRENCIES.map((currency) => ({ value: currency, label: currency })),
];

/**
 * Той самий перелік без «будь-якої» — для стану, коли задано межу ціни.
 *
 * Прибрати варіант, а не лише показати помилку: «будь-яка» разом із межею — це
 * рівно те, що схема відхилить (`lib/validation/filter.ts`), тож лишати його у
 * випадайці означало б пропонувати людині шлях у помилку. Та сама доктрина, що
 * у `checkIntervalOptions`: у списку не має бути варіанта, який буде відхилено.
 */
const CURRENCIES_ONLY_OPTIONS = CURRENCIES.map((currency) => ({
  value: currency,
  label: currency,
}));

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

/**
 * Пресети інтервалу для цієї людини — рядками, бо поле форми рядкове.
 *
 * Не на рівні модуля, як решта переліків: доступні варіанти залежать від
 * полиці (`min_check_interval_seconds` з `GET /me`), а не від коду.
 */
function intervalOptions(minCheckIntervalSeconds: number) {
  return checkIntervalOptions(minCheckIntervalSeconds).map(({ value, label }) => ({
    value: String(value),
    label,
  }));
}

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
  "listing_max_age_days",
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
 * Підпис під назвою згорнутої групи: що в ній зараз заповнено.
 *
 * Без нього акордеон коштував би дорожче, ніж дає: щоб дізнатися, чи є в групі
 * умови, довелося б розгортати всі по черзі — тобто рівно та робота, від якої
 * групування й мало позбавити. Порожня група каже про себе «будь-які».
 */
function summarize(parts: (string | false | null | undefined)[], empty: string): string {
  const filled = parts.filter((part): part is string => typeof part === "string" && part !== "");
  return filled.length > 0 ? filled.join(" · ") : empty;
}

/**
 * Групи полів форми — і те, які з них розгорнуті на старті.
 *
 * Розгорнута рівно одна: «Що шукаємо». Це та група, без якої фільтр не має
 * сенсу, і саме вона стоїть між людиною й кнопкою «Створити». Решта — уточнення
 * (ціна, стан, пороги зниження, частота), і в переважної більшості фільтрів
 * вони лишаються порожніми: людині, якій потрібен один запит по категорії, тепер
 * не треба гортати повз чотири блоки полів, щоб дістатися до збереження.
 *
 * У режимі редагування набір теж не міняється: група, у якій щось заповнено,
 * повідомляє про це підписом, тож розгортати її наперед не треба.
 */
const DEFAULT_OPEN_GROUPS = ["search"];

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
export function FilterForm({
  filter,
  minCheckIntervalSeconds = FALLBACK_MIN_CHECK_INTERVAL_SECONDS,
}: {
  filter?: FilterRead;
  /**
   * Мінімальний інтервал перевірки цієї людини — `min_check_interval_seconds`
   * із `GET /me`, який сторінка читає на сервері й передає сюди пропом.
   *
   * Дефолт — запасне число, а не «нормальне»: воно спрацьовує лише коли
   * профіль не прочитався (див. `FALLBACK_MIN_CHECK_INTERVAL_SECONDS`).
   */
  minCheckIntervalSeconds?: number;
}) {
  const router = useRouter();
  const [formError, setFormError] = useState<string | null>(null);
  const isEdit = filter !== undefined;

  const intervals = useMemo(
    () => intervalOptions(minCheckIntervalSeconds),
    [minCheckIntervalSeconds],
  );
  const schema = useMemo(
    () => makeFilterFormSchema(minCheckIntervalSeconds),
    [minCheckIntervalSeconds],
  );

  const form = useForm<FilterFormInput, unknown, FilterFormValues>({
    resolver: zodResolver(schema),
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
      // Теж не з `params` і теж «порожнє = як у всіх»: у запиті до OLX віку
      // немає, відсічку робить воркер по даті створення з видачі.
      listing_max_age_days:
        filter?.listing_max_age_days === null || filter?.listing_max_age_days === undefined
          ? ""
          : String(filter.listing_max_age_days),
      // Дефолт нового фільтра мусить бути з дозволених цій людині: 5 хвилин на
      // free — це готова помилка ще до того, як людина щось обрала.
      check_interval_seconds: String(
        filter?.check_interval_seconds ?? defaultCheckInterval(minCheckIntervalSeconds),
      ),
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

  // Підписи згорнутих груп читають ті самі поля, що й самі групи, тож стежимо
  // за ними тут. `useWatch` на весь об'єкт форми, а не по полю на хук: груп
  // п'ять, і п'ятнадцять окремих підписок коштували б дорожче за один рендер.
  const values = useWatch({ control: form.control });
  const priceSummary = summarize(
    [
      values.price_from && values.price_to
        ? `${values.price_from}–${values.price_to}`
        : values.price_from
          ? `від ${values.price_from}`
          : values.price_to
            ? `до ${values.price_to}`
            : null,
      values.currency,
    ],
    "будь-яка ціна",
  );
  // Валюта обов'язкова лише разом із межею ціни (той самий `.refine`, що в
  // `lib/validation/filter.ts`). Показуємо це під полем ще до «Зберегти»:
  // випадайка з варіантом «будь-яка» сама по собі виглядає необов'язковою, і
  // дізнатись інше з помилки після сабміту — найгірший момент для цього.
  const currencyRequired = Boolean(values.price_from || values.price_to);
  const dropSummary = summarize(
    [
      values.price_drop_min_percent ? `від ${values.price_drop_min_percent} %` : null,
      values.price_drop_min_amount ? `або від ${values.price_drop_min_amount}` : null,
    ],
    "як у всіх: 5 % або 500",
  );
  const conditionSummary = summarize(
    [
      values.state?.length
        ? values.state.map((state) => STATE_LABELS[state as keyof typeof STATE_LABELS]).join(", ")
        : null,
      values.owner_type
        ? OWNER_TYPE_LABELS[values.owner_type as keyof typeof OWNER_TYPE_LABELS]
        : null,
    ],
    "будь-який стан, будь-хто",
  );
  const checkSummary = summarize(
    [
      intervals.find((option) => option.value === values.check_interval_seconds)?.label,
      values.listing_max_age_days ? `свіжіші за ${values.listing_max_age_days} діб` : null,
      values.is_active ? null : "вимкнено",
    ],
    "",
  );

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

        {/*
          Попередження — над групами, а не в тій, якої вони стосуються: воно
          говорить про умову, яку OLX більше не приймає, і всередині згорнутої
          групи його не було б видно взагалі. Це якраз те, що людина має
          побачити, не розгортаючи нічого.
        */}
        <FilterWarnings warnings={warnings} filters={shownFilters} onClear={clearWarned} />

        {/*
          Групи згорнуті, крім першої. Кожна лишається в DOM і згорнутою (див.
          `components/ui/accordion.tsx`), тож значення полів усередині живі: і
          для `react-hook-form`, і для відправки.

          `multiple` — щоб людина могла тримати відкритими дві групи одразу:
          ціна й пороги зниження ціни правляться разом частіше, ніж окремо.
        */}
        <Accordion defaultValue={DEFAULT_OPEN_GROUPS} multiple>
          <AccordionItem value="search">
            <AccordionTrigger summary="запит, слова-виключення, категорія, місце">
              Що шукаємо
            </AccordionTrigger>
            <AccordionContent>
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
                  description={`Одне слово або фраза на рядок, до ${MAX_EXCLUDE_WORDS}.`}
                  hint={
                    <>
                      Оголошення, у назві чи описі якого зустрінеться будь-яке з цих слів, ви не
                      отримаєте. Збіг рахується за цілим словом: «ігри» не зачепить «тигри». Інші
                      форми слова самі не підставляються — «ігор» треба вписати окремим рядком.
                    </>
                  }
                />

                <CategoryField />
                <LocationFields />
              </FieldGroup>
            </AccordionContent>
          </AccordionItem>

          <AccordionItem value="price">
            <AccordionTrigger summary={priceSummary}>Ціна</AccordionTrigger>
            <AccordionContent>
              <FieldGroup>
                <div className="grid gap-5 sm:grid-cols-2">
                  <TextField name="price_from" label="Від" inputMode="decimal" placeholder="5000" />
                  <TextField name="price_to" label="До" inputMode="decimal" placeholder="20000" />
                </div>
                <SelectField
                  name="currency"
                  label="Валюта"
                  options={currencyRequired ? CURRENCIES_ONLY_OPTIONS : CURRENCY_OPTIONS}
                  placeholder={currencyRequired ? "оберіть валюту" : "будь-яка"}
                  description={currencyRequired ? "Обов'язкова разом із межею ціни." : undefined}
                />
              </FieldGroup>
            </AccordionContent>
          </AccordionItem>

          <AccordionItem value="price-drop">
            <AccordionTrigger summary={dropSummary}>Коли писати про зниження ціни</AccordionTrigger>
            <AccordionContent>
              <FieldGroup>
                <div className="grid gap-5 sm:grid-cols-2">
                  <TextField
                    name="price_drop_min_percent"
                    label="Від, %"
                    inputMode="decimal"
                    placeholder="5"
                    description="Порожнє — як у всіх (5 %)."
                    hint="Два значення поруч не дублюють одне одного: відсотки ловлять дешеві товари, де гривні мало важать, а сума — дорогі, де мало важать відсотки. Щоб отримувати лише великі знижки, підніміть обидва."
                  />
                  <TextField
                    name="price_drop_min_amount"
                    label="Або від, грошей"
                    inputMode="decimal"
                    placeholder="500"
                    description="Порожнє — як у всіх (500)."
                    hint="Рахується у валюті оголошення: курсів ми не перераховуємо."
                  />
                </div>
                <p className="text-muted-foreground text-xs leading-relaxed">
                  Сповіщення прийде, щойно спрацює <strong>будь-яке</strong> з двох значень.
                </p>
              </FieldGroup>
            </AccordionContent>
          </AccordionItem>

          <AccordionItem value="condition">
            <AccordionTrigger summary={conditionSummary}>Стан і продавець</AccordionTrigger>
            <AccordionContent>
              <FieldGroup>
                <MultiSelectField
                  name="state"
                  label="Стан товару"
                  options={STATE_OPTIONS}
                  placeholder="будь-який"
                />
                <SelectField
                  name="owner_type"
                  label="Тип продавця"
                  options={OWNER_TYPE_OPTIONS}
                  placeholder="будь-хто"
                />
              </FieldGroup>
            </AccordionContent>
          </AccordionItem>

          {/*
            Додаткові фільтри категорії — власна група, і саме тому вона тут, а
            не всередині «Що шукаємо»: набір полів у ній залежить від обраної
            категорії, і в більшості категорій її немає взагалі. Секція сама
            вирішує, чи їй бути (`category-filter-fields.tsx`), тож обгортка
            з'являється й зникає разом із нею.
          */}
          <CategoryFilterFields
            categoryId={categoryValue}
            filters={shownFilters}
            isLoading={categoryFilters.isLoading}
            error={categoryFilters.error}
            initialParams={filter?.params}
            warnings={warnings}
          />

          <AccordionItem value="check">
            <AccordionTrigger summary={checkSummary}>Перевірка</AccordionTrigger>
            <AccordionContent>
              <FieldGroup>
                <SelectField
                  name="check_interval_seconds"
                  label="Як часто перевіряти"
                  options={intervals}
                  description={`Частіше ніж ${formatInterval(minCheckIntervalSeconds)} не можна.`}
                />

                <TextField
                  name="listing_max_age_days"
                  label="Не писати про оголошення, старші за, діб"
                  inputMode="numeric"
                  placeholder="як усюди в сервісі"
                  description="Порожнє — як усюди в сервісі: кілька діб. Для нерухомості й авто варто збільшити: 30, 90, 365."
                  hint={
                    <>
                      Продавці час від часу піднімають старі оголошення, і OLX показує їх серед
                      найновіших. Це обмеження відсікає такі знахідки: старші за вказане число діб
                      сповіщення не варті. Для нерухомості й авто його варто збільшити — там
                      оголошення живуть місяцями, і щойно створений фільтр цілком може вперше
                      побачити старе. На повтори воно не впливає: про що цей фільтр уже писав,
                      вдруге не прийде за будь-якого значення.
                    </>
                  }
                />

                <Controller
                  control={form.control}
                  name="is_active"
                  render={({ field }) => (
                    <Field orientation="horizontal">
                      <FieldContent>
                        <FieldTitle>Фільтр увімкнено</FieldTitle>
                        <FieldDescription>
                          Вимкнений фільтр зберігається, але нових оголошень не шукає.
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
            </AccordionContent>
          </AccordionItem>
        </Accordion>

        {preservedParams.length > 0 ? (
          <InfoNote>
            У цього фільтра є {preservedParams.length === 1 ? "додаткова умова" : "додаткові умови"}
            , яких ця форма не показує. Вони збережуться без змін.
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
