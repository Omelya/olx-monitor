"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Controller, FormProvider, useForm } from "react-hook-form";
import { toast } from "sonner";

import { ButtonLink } from "@/components/button-link";
import { FormAlert } from "@/components/form-alert";
import { SelectField } from "@/components/form/select-field";
import { TextField } from "@/components/form/text-field";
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
import type { FilterRead } from "@/lib/api/types";
import { createFilterAction, updateFilterAction } from "@/lib/filters/actions";
import { paramsToFormFields, readOnlyParamLabels } from "@/lib/filters/params";
import { FILTERS_ROUTE, LOGIN_ROUTE } from "@/lib/routes";
import {
  CHECK_INTERVAL_OPTIONS,
  CURRENCIES,
  filterFormSchema,
  type FilterFormInput,
  type FilterFormValues,
} from "@/lib/validation/filter";

const DEFAULT_CHECK_INTERVAL = "300";

const CURRENCY_OPTIONS = [
  { value: "", label: "будь-яка" },
  ...CURRENCIES.map((currency) => ({ value: currency, label: currency })),
];

const INTERVAL_OPTIONS = CHECK_INTERVAL_OPTIONS.map(({ value, label }) => ({
  value: String(value),
  label,
}));

const FORM_FIELDS = [
  "name",
  "query",
  "category_id",
  "region_id",
  "city_id",
  "price_from",
  "price_to",
  "currency",
  "check_interval_seconds",
  "is_active",
] as const;

type FormField = (typeof FORM_FIELDS)[number];

function isFormField(value: string): value is FormField {
  return (FORM_FIELDS as readonly string[]).includes(value);
}

/**
 * Форма створення й редагування фільтра.
 *
 * Один компонент на обидва режими: поля однакові, різниця лише в тому, яка
 * дія викликається і куди ведемо після успіху.
 *
 * ⚠️ Категорія, регіон і місто — це поки числові ідентифікатори OLX, а не
 * випадні списки. Розвідка внутрішнього API (`docs/olx-api/README.md`, §1)
 * показала: окремого JSON-ендпоінта з деревом категорій в OLX **немає** (воно
 * вшите в HTML сторінки пошуку), а довідник регіонів хоч і є
 * (`/api/v1/geo-encoder/regions/`), але з браузера недосяжний — його не пускає
 * ні CORS, ні WAF OLX (§2.1). Проксі-ендпоінтів у нашому бекенді теж поки
 * немає. Захардкодити список категорій було б гірше, ніж чесне числове поле:
 * такий список розійшовся б із реальністю мовчки.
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
      check_interval_seconds: String(filter?.check_interval_seconds ?? DEFAULT_CHECK_INTERVAL),
      is_active: filter?.is_active ?? true,
    },
  });

  const preservedParams = readOnlyParamLabels(filter?.params);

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

    let anchored = false;
    for (const [field, message] of Object.entries(result.fieldErrors)) {
      if (isFormField(field)) {
        form.setError(field, { message });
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

            <InfoNote>
              Категорія, регіон і місто задаються числовим ідентифікатором OLX — випадних списків
              поки немає. Довідника категорій OLX не віддає взагалі, а довідник регіонів (
              <code>/api/v1/geo-encoder/regions/</code>) із браузера недосяжний. Це тимчасово:
              з&apos;являться довідники — з&apos;являться і списки з пошуком. Можна лишити поля
              порожніми і звузити пошук самим запитом.
            </InfoNote>

            <TextField
              name="category_id"
              label="Категорія (ID)"
              inputMode="numeric"
              placeholder="85"
            />
            <div className="grid gap-5 sm:grid-cols-2">
              <TextField
                name="region_id"
                label="Область (ID)"
                inputMode="numeric"
                placeholder="25"
              />
              <TextField name="city_id" label="Місто (ID)" inputMode="numeric" placeholder="268" />
            </div>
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
