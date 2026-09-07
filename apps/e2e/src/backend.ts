import { randomUUID } from "node:crypto";

import { grantRole, verifyAccountEmail, type WatchStatus } from "./db";
import { nextTotp, totp } from "./totp";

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
  /**
   * Власні пороги зниження ціни — теж окремо від `params` і теж **рядками**:
   * на бекенді це `Decimal` (`app/schemas/filter.py::FilterRead`), і прохід
   * через `number` додав би похибку подвійної точності рівно там, де
   * вирішується доля сповіщення.
   *
   * 🔴 `null` тут означає «дефолт сервісу» (5 % / 500 ₴), а не нуль. Різниця
   * не косметична: нуль означав би «писати про будь-яку зміну ціни».
   */
  price_drop_min_percent: string | null;
  price_drop_min_amount: string | null;
  check_interval_seconds: number;
  warnings: FilterWarning[];
}

/**
 * Стеження так, як його віддає `GET /watches` — рівно ті поля, за якими
 * тести перевіряють, що доїхало до бази.
 */
export interface WatchRecord {
  id: number;
  listing: { id: number; title: string; price: string | null; currency: string | null };
  check_interval_seconds: number;
  notify_price: boolean;
  notify_content: boolean;
  notify_removed: boolean;
  /**
   * Цільова ціна, рядком з тієї ж причини, що й пороги фільтра.
   *
   * 🔴 `null` тут — **значуще значення**, а не «не задано»: це «порога немає,
   * пишемо про будь-яку зміну ціни». Єдине поле стеження, для якого `null`
   * у `PATCH` щось означає (`app/schemas/watch.py::_CLEARABLE`).
   */
  target_price: string | null;
  /** `null` рівно тоді, коли `null` і `target_price` — це стереже CHECK у БД. */
  target_currency: string | null;
  is_active: boolean;
  status: WatchStatus;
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
    /** Рядком, як їх приймає й віддає API: `"10.00"`, а не `10`. */
    price_drop_min_percent?: string;
    price_drop_min_amount?: string;
  } = {},
): Promise<FilterRecord> {
  return call<FilterRecord>("/filters", {
    method: "POST",
    token: account.tokens.access_token,
    body: JSON.stringify({
      name,
      params,
      exclude_words: overrides.exclude_words ?? [],
      // `null`, а не пропуск поля: так тест бачить у тілі запиту те саме, що
      // означає порожнє поле у формі, — «дефолт сервісу».
      price_drop_min_percent: overrides.price_drop_min_percent ?? null,
      price_drop_min_amount: overrides.price_drop_min_amount ?? null,
      check_interval_seconds: overrides.check_interval_seconds ?? 300,
      is_active: overrides.is_active ?? true,
    }),
  });
}

export async function listFilters(account: Account): Promise<FilterRecord[]> {
  return call<FilterRecord[]>("/filters", { token: account.tokens.access_token });
}

/** Список своїх стежень, найновіші згори. Пагінації в API немає. */
export async function listWatches(account: Account): Promise<WatchRecord[]> {
  return call<WatchRecord[]>("/watches", { token: account.tokens.access_token });
}

/**
 * Канал сповіщень так, як його віддає `GET /channels`.
 *
 * ⚠️ Полів про **стан доставки тут немає** — і не через неповноту цього типу:
 * їх немає в самій відповіді API (`NotificationChannelRead`). Єдиний сигнал
 * про здоров'я приймача — булеве `is_active`, яке сервер гасить, коли приймач
 * відповів 410.
 */
export interface ChannelRecord {
  id: number;
  type: "telegram" | "email" | "webpush" | "webhook";
  is_active: boolean;
  email: string | null;
  webhook_url: string | null;
  created_at: string;
  /**
   * Чим скінчилася остання спроба доставки; `null` — доставок ще не було.
   *
   * `is_active` цього не заміняє: канал гасне лише на остаточній відмові, а
   * приймач, який падає з 500, лишає його активним і нічого не доставляє.
   */
  last_delivery: {
    status: "pending" | "sent" | "failed";
    failure: "no_channel" | "send_failed" | null;
    attempted_at: string;
    sent_at: string | null;
  } | null;
}

/** Список своїх каналів, найновіші згори. */
export async function listChannels(account: Account): Promise<ChannelRecord[]> {
  return call<ChannelRecord[]>("/channels", { token: account.tokens.access_token });
}

/**
 * Адміністратор із увімкненою 2FA — те, без чого адмінка не відкривається.
 *
 * ⚠️ **Мінімальна версія фікстури.** Її розширюватиме наступна задача хвилі
 * (повна e2e-фікстура адміна); тут зроблено рівно те, без чого не працює
 * жоден адмінський сценарій.
 *
 * Три кроки, і кожен обов'язковий:
 *
 * 1. **Роль** — прямим UPDATE (`grantRole`), бо через API її видає лише вже
 *    наявний суперадмін: щоб завести першого, потрібен перший. Те саме коло
 *    розриває й `scripts/grant_role.py` на бекенді.
 * 2. **2FA** — справжнім шляхом через API (`/me/mfa/setup` + `/confirm`), а не
 *    записом у базу: секрет там лежить **зашифрованим**, і підкласти його
 *    руками означало б повторити схему шифрування бекенда в тестах, де вона
 *    мовчки розійдеться з першою ж зміною ключа.
 * 3. **Підтверджена пошта** — уже робить `createAccount()`.
 *
 * 🔴 **Без 2FA бекенд віддасть `403 admin_mfa_required` на кожен адмінський
 * маршрут**, і тест побачить екран-гейт замість розділу, який перевіряє.
 *
 * ⚠️ **Токени в поверненому `Account` — від входу ДО ввімкнення 2FA**, і вони
 * лишаються робочими: увімкнення другого фактора наявні сесії не відкликає.
 * Для запитів до API з тесту цього досить; вхід у браузері — це вже два кроки
 * (див. `signInAsAdmin` у `fixtures.ts`).
 */
export interface AdminAccount extends Account {
  /** Секрет TOTP — тест грає ним роль застосунку-автентифікатора. */
  totpSecret: string;
  /** Код, витрачений на підтвердження підключення: удруге він не спрацює. */
  usedCode: string;
  role: "moderator" | "superadmin";
}

export async function createAdminAccount(
  role: "moderator" | "superadmin" = "superadmin",
  prefix = "e2e-admin",
): Promise<AdminAccount> {
  const account = await createAccount(prefix);
  await grantRole(account.email, role);

  const setup = await call<{ secret: string; provisioning_uri: string }>("/me/mfa/setup", {
    method: "POST",
    token: account.tokens.access_token,
  });
  const usedCode = totp(setup.secret);
  await call<unknown>("/me/mfa/confirm", {
    method: "POST",
    token: account.tokens.access_token,
    body: JSON.stringify({ code: usedCode }),
  });

  return { ...account, totpSecret: setup.secret, usedCode, role };
}

/** Наступний код TOTP, гарантовано не той, що вже витрачений. */
export function freshTotp(secret: string, used: string): string {
  return nextTotp(secret, used);
}
