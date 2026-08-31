import { randomUUID } from "node:crypto";

import { verifyAccountEmail } from "./db";

/**
 * Прямий клієнт до API — те, чим тести **готують** собі дані.
 *
 * Через UI створюється тільки те, що UI і перевіряється. Усе інше (користувач
 * для тесту про історію, чужий фільтр для тесту про ізоляцію) робиться тут:
 * інакше кожен тест починався б із півхвилини клікання, а падіння в підготовці
 * виглядало б як падіння того, що насправді перевіряють.
 *
 * Звичайний `fetch`, а не `APIRequestContext` Playwright: цим запитам не
 * потрібні ні куки браузера, ні його проксі — навпаки, вони мають ходити повз.
 */

const API_URL = process.env.E2E_API_URL ?? "http://api:8000";

/** Пароль однаковий на всіх тестових користувачів — секрету тут немає. */
export const PASSWORD = "e2e-correct-horse-battery";

export interface TokenPair {
  access_token: string;
  refresh_token: string;
}

export interface Account {
  id: number;
  email: string;
  password: string;
  tokens: TokenPair;
}

export interface FilterParams {
  query?: string;
  category_id?: number;
  region_id?: number;
  city_id?: number;
  district_id?: number;
  /** Радіус навколо міста, км. Вимагає `city_id` (§3.6.3 розвідки). */
  distance?: number;
  price_from?: number;
  price_to?: number;
  currency?: string;
  state?: string[];
  owner_type?: string;
  sort_by?: string;
  /**
   * Категорійні фільтри OLX (`filter_float_total_area:from`,
   * `filter_enum_heating`, …). Перелічити їх неможливо: набір залежить від
   * категорії, а імена містять `:` — саме так їх розуміє OLX.
   */
  [key: string]: unknown;
}

/**
 * Розходження збереженого фільтра з поточним станом OLX — обчислюється при
 * читанні, у БД не зберігається (`app/schemas/filter.py::FilterWarning`).
 */
export interface FilterWarning {
  param: string;
  value: string;
  reason: "value_gone";
  message: string;
}

export interface FilterRecord {
  id: number;
  name: string;
  is_active: boolean;
  params: FilterParams;
  /** Мінус-слова — окремо від `params`: у запит до OLX вони не їдуть. */
  exclude_words: string[];
  check_interval_seconds: number;
  warnings: FilterWarning[];
}

/**
 * Email під конкретний тест.
 *
 * Унікальність — не «щоб не сваритися», а умова незалежності: тести йдуть
 * паралельно й у спільній базі, тож два прогони з тим самим ящиком побачили б
 * дані одне одного.
 */
export function uniqueEmail(prefix = "e2e"): string {
  // `example.com`, а не `.test`: валідатор email на бекенді відхиляє
  // зарезервовані TLD, і зареєструватися з `@example.test` неможливо.
  return `${prefix}-${randomUUID()}@example.com`;
}

async function call<T>(path: string, init: RequestInit & { token?: string } = {}): Promise<T> {
  const { token, headers, ...rest } = init;
  const response = await fetch(`${API_URL}${path}`, {
    ...rest,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${init.method ?? "GET"} ${path} → ${response.status}: ${body}`);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

/**
 * Зареєструвати користувача й одразу отримати пару токенів.
 *
 * Пошта акаунта за замовчуванням **підтверджена** (прямим UPDATE, див.
 * `verifyAccountEmail`): інакше гейт на створення закривав би фільтри й канали
 * майже в кожному спеку, і замість своєї теми кожен перевіряв би `403`.
 *
 * `verified: false` — для тих, хто перевіряє сам гейт і справжній шлях
 * підтвердження (`tests/account-email.spec.ts`).
 */
export async function createAccount(
  prefix?: string,
  options: { verified?: boolean } = {},
): Promise<Account> {
  const email = uniqueEmail(prefix);
  const user = await call<{ id: number; email: string }>("/auth/register", {
    method: "POST",
    body: JSON.stringify({ email, password: PASSWORD }),
  });
  if (options.verified ?? true) {
    await verifyAccountEmail(user.email);
  }
  const tokens = await login(email, PASSWORD);
  return { id: user.id, email: user.email, password: PASSWORD, tokens };
}

export async function login(email: string, password: string): Promise<TokenPair> {
  return call<TokenPair>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export async function createFilter(
  account: Account,
  name: string,
  params: FilterParams = { query: "e2e" },
  overrides: {
    is_active?: boolean;
    check_interval_seconds?: number;
    exclude_words?: string[];
  } = {},
): Promise<FilterRecord> {
  return call<FilterRecord>("/filters", {
    method: "POST",
    token: account.tokens.access_token,
    body: JSON.stringify({
      name,
      params,
      exclude_words: overrides.exclude_words ?? [],
      check_interval_seconds: overrides.check_interval_seconds ?? 300,
      is_active: overrides.is_active ?? true,
    }),
  });
}

export async function listFilters(account: Account): Promise<FilterRecord[]> {
  return call<FilterRecord[]>("/filters", { token: account.tokens.access_token });
}
