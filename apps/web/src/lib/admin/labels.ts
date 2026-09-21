/**
 * Підписи адмінки: ролі, полиці, дії журналу.
 *
 * Модуль **чистий** (без `server-only` й без мережі) — як `auth/roles.ts` і
 * `admin/overview.ts`, — щоб розкладку перевіряв `node --test`.
 *
 * 🔴 **Скрізь `Record<Union, …>`, а не мапа з `satisfies`.** Перелік мусить
 * бути **повним**: новий член об'єднання в схемі має ламати `pnpm typecheck`
 * тут-таки, а не тихо доїжджати до екрана сирим кодом `superadmin`. Це та
 * сама пастка, через яку з дозволених статусів історії колись випав
 * `archived` (`lib/notifications/params.ts`).
 */

import type { AdminAction, PlanName, UserRole } from "@/lib/api/types";

/** Роль людською мовою. */
export const ROLE_LABEL: Record<UserRole, string> = {
  user: "Користувач",
  moderator: "Модератор",
  superadmin: "Суперадмін",
};

/** Полиця людською мовою. Числа полиці беруться з `GET /plans`, а не звідси. */
export const PLAN_LABEL: Record<PlanName, string> = {
  free: "Безкоштовна",
  paid: "Платна",
};

/**
 * Дія журналу людською мовою.
 *
 * Формулювання **безособові й у доконаному виді** («Заблоковано акаунт», а не
 * «Заблокувати»): журнал розповідає про те, що вже сталося, а хто саме це
 * зробив, стоїть окремим рядком поруч. Наказовий спосіб читався б як кнопка.
 */
export const ACTION_LABEL: Record<AdminAction, string> = {
  plan_changed: "Змінено полицю",
  user_blocked: "Заблоковано акаунт",
  user_unblocked: "Розблоковано акаунт",
  role_changed: "Змінено роль",
  user_content_viewed: "Переглянуто вміст акаунта",
  source_toggled: "Перемкнуто джерело оголошень",
};

/**
 * Чи є дія «важкою» — тобто такою, що відбирає доступ або роздає права.
 *
 * Потрібно рівно для одного: журнал не фарбується весь, але блокування й
 * видача ролі мають вирізнятися з десятка змін полиці. Це **не** оцінка того,
 * чи дія правильна.
 */
export const ACTION_IS_SENSITIVE: Record<AdminAction, boolean> = {
  plan_changed: false,
  user_blocked: true,
  user_unblocked: false,
  role_changed: true,
  user_content_viewed: true,
  // Не «важка» в сенсі цього переліку: вона нікому не відбирає доступ і не
  // роздає прав. Те, що вона міняє поведінку сервісу для всіх, робить її
  // помітною сама по собі — у журналі таких рядків одиниці на місяць.
  source_toggled: false,
};

/**
 * Підпис значення в `details` журналу.
 *
 * 🔴 **Журнал ніколи не показує секретів, і сирий дамп JSON — найкоротший
 * шлях до того, щоб колись показати.** `details` описує «було → стало» (полиця
 * `free` → `paid`, роль `user` → `moderator`), тож значення проходять через
 * ті самі словники, що й решта екранів: людина бачить «Безкоштовна →
 * Платна», а не `{"from":"free","to":"paid"}`.
 *
 * Невідоме значення повертається як є — це не привід ховати рядок журналу,
 * але й вигадувати йому переклад нема з чого.
 */
export function detailValueLabel(value: unknown): string {
  if (value === null || value === undefined) {
    return "—";
  }
  if (typeof value === "string") {
    return (
      (ROLE_LABEL as Record<string, string | undefined>)[value] ??
      (PLAN_LABEL as Record<string, string | undefined>)[value] ??
      value
    );
  }
  if (typeof value === "boolean") {
    // 🔴 Голе `false` у журналі не значить нічого. Саме так виглядає
    // `details` блокування (`{"is_active": false}`), і без цієї гілки рядок
    // «Заблоковано акаунт … false» читався б як збій виводу, а не як запис.
    return value ? "так" : "ні";
  }
  if (typeof value === "number") {
    return String(value);
  }
  // Вкладені об'єкти в `details` не передбачені контрактом, але якщо колись
  // з'являться — краще коротка позначка, ніж `[object Object]` на екрані.
  return "…";
}

/** Одна пара «поле → значення» з `details`, уже в підписаному вигляді. */
export interface DetailEntry {
  /** Підпис поля українською. */
  label: string;
  value: string;
}

/** Підписи відомих ключів `details`. Решта ключів показуються як є. */
const DETAIL_KEY_LABEL: Record<string, string> = {
  from: "Було",
  to: "Стало",
  plan: "Полиця",
  role: "Роль",
  is_active: "Доступ",
};

/**
 * Ключі, чиї булеві значення мають власні підписи замість спільних «так/ні».
 *
 * ⚠️ Заведено рівно заради `is_active`: блокування пише `{"is_active":
 * false}`, і без цього рядок журналу виглядав би як «Заблоковано акаунт …
 * false» — тобто дамп поля замість запису. «Доступ: відібрано» називає те,
 * що людина шукає в журналі очима.
 */
const DETAIL_BOOLEAN_LABEL: Record<string, { yes: string; no: string }> = {
  is_active: { yes: "повернуто", no: "відібрано" },
};

/**
 * `details` → перелік підписаних пар.
 *
 * Пара `from`/`to` виводиться першою й саме в цьому порядку: «було → стало»
 * читається як речення. Покладатися на порядок ключів у відповіді не можна —
 * `Object.keys()` віддає порядок **вставки**, тобто той, у якому JSON зібрав
 * бекенд, і `{"to": …, "from": …}` показав би зміну навпаки.
 */
export function detailEntries(details: Record<string, unknown> | null | undefined): DetailEntry[] {
  if (!details) {
    return [];
  }
  const keys = Object.keys(details);
  const ordered = [
    ...["from", "to"].filter((key) => keys.includes(key)),
    ...keys.filter((key) => key !== "from" && key !== "to"),
  ];
  return ordered.map((key) => {
    const value = details[key];
    const booleanCopy = DETAIL_BOOLEAN_LABEL[key];
    return {
      label: DETAIL_KEY_LABEL[key] ?? key,
      value:
        booleanCopy && typeof value === "boolean"
          ? value
            ? booleanCopy.yes
            : booleanCopy.no
          : detailValueLabel(value),
    };
  });
}

/**
 * Короткий підпис сигналу — те, що людина читає замість коду.
 *
 * ⚠️ **Не `Record<Union, …>`, і повнота тут недосяжна:** `code` приходить
 * звичайним рядком (схема так і каже — «стабільний код», а не об'єднання),
 * тож ламати збірку на новому сигналі нічим. Тому невідомий код показується
 * як є: побачити сирий `new_signal` краще, ніж не побачити підстави взагалі.
 *
 * 🔴 **Підпис не замінює `detail`, а лише називає сигнал.** Уся суть — цифри,
 * межі й застереження — лишається в тексті з бекенда, який іде нижче
 * дослівно. Переказувати його тут своїми словами не можна: він написаний
 * разом із порогами й розійдеться з ними при першій же зміні конфіга.
 */
export const SIGNAL_LABEL: Record<string, string> = {
  shared_ip: "Спільна адреса",
  email_alias: "Спільна скринька",
  registration_burst: "Сплеск реєстрацій",
  abuse_burst: "Сплеск відмов",
};
