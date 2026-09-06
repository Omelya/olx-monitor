"use server";

import { revalidatePath } from "next/cache";

import type { ApiFailure, FieldErrors } from "@/lib/api/errors";
import { apiMutate } from "@/lib/api/server";
import type { FilterRead } from "@/lib/api/types";
import { FILTERS_ROUTE, filterRoute } from "@/lib/routes";
import { filterFormSchema } from "@/lib/validation/filter";

import { formFieldsToParams } from "./params";

/**
 * Мутації фільтрів. Викликаються з клієнтських компонентів, виконуються на
 * сервері — токен лишається в httpOnly-куці й до браузера не потрапляє.
 *
 * Дані з форми валідуються **тут ще раз**, тією самою zod-схемою: клієнтська
 * валідація — це зручність, а не захист, і в Server Action може прилетіти
 * що завгодно.
 *
 * ⚠️ Інтервал перевірки — свідомий виняток: тут стоїть схема із **запасним**
 * мінімумом (180 с), ширшим за обидві полиці, а не з числом цієї людини.
 * Причина не в довірі до клієнта, а в тому, хто саме відмовляє: єдина межа
 * полиці — бекенд, і він віддає `422` по полю `check_interval_seconds` із
 * числом саме цієї полиці (`_ensure_interval_allowed` в
 * `apps/api/app/services/filters.py`), яке
 * `toFailure` показує людині. Щоб звузити схему тут, довелося б сходити в
 * `/me` через `apiQuery`, а він на протухлому токені робить `redirect` на
 * `/login` замість того, щоб оновити токен, як `apiMutate`, — тобто
 * найдовша форма в застосунку губилася б на «Зберегти» замість збереження.
 * Полиця, отже, звужує **форму** (`FilterForm` отримує число пропом зі
 * сторінки), а тут лишається загальна межа.
 */

export type ActionResult =
  | { ok: true; filter: FilterRead }
  | { ok: false; code: string; message: string; fieldErrors: FieldErrors };

export type VoidActionResult =
  { ok: true } | { ok: false; code: string; message: string; fieldErrors: FieldErrors };

/**
 * `params.price_to` → `price_to`.
 *
 * Бекенд адресує поля так, як вони лежать у тілі запиту, а у формі вкладеності
 * немає: `params` там розкладені в плоскі поля.
 */
function mapFieldErrors(fieldErrors: FieldErrors): FieldErrors {
  const mapped: FieldErrors = {};
  for (const [field, message] of Object.entries(fieldErrors)) {
    mapped[field.startsWith("params.") ? field.slice("params.".length) : field] = message;
  }
  return mapped;
}

function toFailure(failure: ApiFailure): {
  ok: false;
  code: string;
  message: string;
  fieldErrors: FieldErrors;
} {
  return {
    ok: false,
    code: failure.code,
    message: failure.message,
    fieldErrors: mapFieldErrors(failure.fieldErrors),
  };
}

/** Помилки zod у той самий формат, що й помилки бекенду. */
function toValidationFailure(issues: { path: PropertyKey[]; message: string }[]) {
  const fieldErrors: FieldErrors = {};
  for (const issue of issues) {
    const field = issue.path.map(String).join(".");
    if (field) {
      fieldErrors[field] ??= issue.message;
    }
  }
  return {
    ok: false as const,
    code: "validation_error",
    message: "Перевірте заповнені поля",
    fieldErrors,
  };
}

export async function createFilterAction(input: unknown): Promise<ActionResult> {
  const parsed = filterFormSchema.safeParse(input);
  if (!parsed.success) {
    return toValidationFailure(parsed.error.issues);
  }
  const values = parsed.data;

  const result = await apiMutate((client) =>
    client.POST("/filters", {
      body: {
        name: values.name,
        params: formFieldsToParams(values),
        // Поруч із `params`, а не всередині: виключні слова в запит до OLX не
        // їдуть — відсів робить воркер уже по отриманій видачі.
        exclude_words: values.exclude_words,
        // Рядком, а не числом: на бекенді це `Decimal`, і зайвий прохід через
        // подвійну точність тут нічого не додає, крім похибки. `null` —
        // «дефолт сервісу», а не нуль.
        price_drop_min_percent: values.price_drop_min_percent,
        price_drop_min_amount: values.price_drop_min_amount,
        // А оце вже число, а не рядок: на бекенді `int`, округлювати нічого.
        // `null` — «як усюди в сервісі», а не нуль (нуль там 422).
        listing_max_age_days: values.listing_max_age_days,
        check_interval_seconds: values.check_interval_seconds,
        is_active: values.is_active,
      },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(FILTERS_ROUTE);
  return { ok: true, filter: result.data };
}

export async function updateFilterAction(filterId: number, input: unknown): Promise<ActionResult> {
  const parsed = filterFormSchema.safeParse(input);
  if (!parsed.success) {
    return toValidationFailure(parsed.error.issues);
  }
  const values = parsed.data;

  // Поточні параметри читаємо на сервері, а не приймаємо від клієнта: `PUT`
  // замінює `params` цілком, і саме з цього об'єкта переносяться поля, яких
  // у формі немає (`state`, `sort_by`, категорійні фільтри OLX).
  const current = await apiMutate((client) =>
    client.GET("/filters/{filter_id}", { params: { path: { filter_id: filterId } } }),
  );
  if (!current.ok) {
    return toFailure(current.failure);
  }

  const result = await apiMutate((client) =>
    client.PUT("/filters/{filter_id}", {
      params: { path: { filter_id: filterId } },
      body: {
        name: values.name,
        params: formFieldsToParams(values, current.data.params),
        // PUT замінює поле цілком, і форма завжди шле повний список — саме
        // тому переносити щось із `current` тут не треба (на відміну від
        // `params`, де є ключі, яких форма не показує).
        exclude_words: values.exclude_words,
        // PUT замінює й ці поля: порожні в формі означають `null`, тобто
        // «поверни дефолт сервісу».
        price_drop_min_percent: values.price_drop_min_percent,
        price_drop_min_amount: values.price_drop_min_amount,
        listing_max_age_days: values.listing_max_age_days,
        check_interval_seconds: values.check_interval_seconds,
        is_active: values.is_active,
      },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(FILTERS_ROUTE);
  revalidatePath(filterRoute(filterId));
  return { ok: true, filter: result.data };
}

export async function setFilterActiveAction(
  filterId: number,
  isActive: boolean,
): Promise<ActionResult> {
  const result = await apiMutate((client) =>
    client.PATCH("/filters/{filter_id}/active", {
      params: { path: { filter_id: filterId } },
      body: { is_active: isActive },
    }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(FILTERS_ROUTE);
  return { ok: true, filter: result.data };
}

export async function deleteFilterAction(filterId: number): Promise<VoidActionResult> {
  const result = await apiMutate((client) =>
    client.DELETE("/filters/{filter_id}", { params: { path: { filter_id: filterId } } }),
  );

  if (!result.ok) {
    return toFailure(result.failure);
  }
  revalidatePath(FILTERS_ROUTE);
  return { ok: true };
}
