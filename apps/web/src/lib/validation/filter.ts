import { z } from "zod";

import type { Currency, ItemState, OwnerType } from "@/lib/api/types";
import { isRangeKey, RANGE_FROM, RANGE_TO } from "@/lib/filters/category-params";
import { optionalDecimal } from "@/lib/validation/decimal";

/**
 * Валідація форми фільтра.
 *
 * Межі повторюють ті, що віддає `/openapi.json` (`FilterCreate`, `FilterParams`):
 * так користувач бачить помилку одразу, без походу на бекенд. Бекенд усе одно
 * перевіряє все повторно — тут це лише зручність.
 *
 * Усі поля в формі — рядки (так їх віддає `<input>`), а на виході схеми вже
 * `number | null`: рівно те, що чекає API.
 */

export const NAME_MAX_LENGTH = 200;
export const QUERY_MAX_LENGTH = 200;
export const MAX_EXCLUDE_WORDS = 50;
export const MAX_EXCLUDE_WORD_LENGTH = 50;
export const MAX_PRICE = 1_000_000_000_000;
/** Стеля власного порога у відсотках — та сама, що в `numeric(5,2)` на бекенді. */
export const MAX_PRICE_DROP_MIN_PERCENT = 100;
/** Стеля власного порога в грошах — те, що вміщає `numeric(14,2)`. */
export const MAX_PRICE_DROP_MIN_AMOUNT = 999_999_999_999.99;
/**
 * Стеля власного порога віку оголошення, доби — та сама, що `MAX_LISTING_MAX_AGE_DAYS`
 * у `apps/api/app/schemas/filter.py`. Десять років: це не «розумна межа», а спосіб
 * зняти відсічку по суті, лишивши поле числовим.
 */
export const MAX_LISTING_MAX_AGE_DAYS = 3650;
/**
 * ⚠️ **Запасне значення, а не межа.** Справжній мінімум залежить від полиці
 * людини і приходить із `GET /me` полем `min_check_interval_seconds`
 * (`apps/api/app/schemas/user.py`, рахує `PlanLimits.resolve()`): на `free` це
 * 21600 с (6 год), на `paid` — 180. Тому і схема, і перелік пресетів нижче —
 * **функції від цього числа**, а не константи.
 *
 * Хардкод тут коштував живої помилки: форма показувала «кожні 3 хвилини» всім,
 * free-користувач обирав їх, проходив клієнтську валідацію й ловив `422` вже
 * після «Зберегти» (борг №31 §7.9). Замінити 180 на 3600 було б тією ж
 * помилкою дзеркально — вона просто переїхала б на платну полицю (і після
 * перегляду сітки §7.9 п. 36 хардкод 3600 був би ще й просто неправильним:
 * free-мінімум переїхав на 21600).
 *
 * Це число використовується лише там, куди відповідь `/me` ще не доїхала або
 * не доїде ніколи (профіль не прочитався). 180 обране свідомо: воно **ширше**
 * за обидві полиці, тож форма нікому не забороняє те, що бекенд дозволяє, —
 * а зайве бекенд відсіє сам. Зворотний вибір (3600) тихо ховав би від платної
 * полиці половину її пресетів.
 */
export const FALLBACK_MIN_CHECK_INTERVAL_SECONDS = 180;
export const MAX_CHECK_INTERVAL_SECONDS = 86_400;

export const CURRENCIES: readonly Currency[] = ["UAH", "USD", "EUR"];

/** `state` у `FilterParams` — мультивибір, OLX приймає масив (§3.5 розвідки). */
export const ITEM_STATES: readonly ItemState[] = ["new", "used"];

/** `owner_type` у `FilterParams` — одиночний вибір: масив OLX відхиляє 400 (§3.5). */
export const OWNER_TYPES: readonly OwnerType[] = ["private", "business"];

/**
 * Пресети радіуса пошуку, км. Той самий перелік, що у випадайці «Відстань» на
 * вебі OLX (`data-testid="distance-dropdown"`).
 *
 * ⚠️ Це **зручність форми, а не контракт**: API OLX приймає будь-яке ціле ≥ 0
 * (§3.6.2 розвідки — `1`, `42`, `101`, `200` працюють так само). Тому схема
 * фільтра нижче перевіряє лише «ціле ≥ 0», а не належність цьому переліку:
 * інакше чужий фільтр із `distance=20`, створений через API, перестав би
 * читатись формою.
 *
 * `0` — «тільки моє місто»: воно ж і відсутність параметра (§3.6.2), тому на
 * виході форми ключ `distance` просто зникає (`lib/filters/params.ts`).
 */
export const DISTANCE_OPTIONS: readonly number[] = [0, 2, 5, 10, 15, 30, 50, 75, 100];

/**
 * Усі пресети інтервалу перевірки. Довільне число тут не потрібне — це не
 * налаштування для інженера.
 *
 * Повний перелік, від найчастішого до найрідшого; хто саме з них доступний
 * цій людині, вирішує `checkIntervalOptions()` за числом її полиці.
 */
const ALL_CHECK_INTERVAL_OPTIONS: readonly { value: number; label: string }[] = [
  { value: 180, label: "кожні 3 хвилини" },
  { value: 300, label: "кожні 5 хвилин" },
  { value: 600, label: "кожні 10 хвилин" },
  { value: 1800, label: "кожні 30 хвилин" },
  { value: 3600, label: "щогодини" },
  { value: 10800, label: "кожні 3 години" },
  { value: 21600, label: "кожні 6 годин" },
  { value: 43200, label: "двічі на добу" },
  { value: 86400, label: "раз на добу" },
];

/**
 * Пресети, доступні людині з таким мінімальним інтервалом.
 *
 * 🔴 Саме тут закривається борг №31: у випадайці не має бути жодного варіанта,
 * який бекенд відхилить. Полагодити лише `.refine` було б недостатньо —
 * людина, яка бачить «кожні 3 хвилини», обере їх і отримає ту саму помилку,
 * просто на клієнті замість сервера.
 *
 * Перелік ніколи не буває порожнім: `MAX_CHECK_INTERVAL_SECONDS` (доба) — це
 * останній пресет, і він переживає будь-який мінімум, який має сенс.
 *
 * ⚠️ Пресет `21600` існує саме тому, що це **поріг** `free`: без нього людині
 * на безкоштовній полиці найшвидшим доступним варіантом була б «двічі на
 * добу», тобто вдвічі повільніше за те, що їй насправді дозволено. Перелік
 * зобов'язаний містити рівно ті значення, які є порогами полиць — інакше
 * фільтрація за `>=` мовчки відбирає у людини її власну швидкість.
 */
export function checkIntervalOptions(
  minCheckIntervalSeconds: number,
): readonly { value: number; label: string }[] {
  return ALL_CHECK_INTERVAL_OPTIONS.filter(({ value }) => value >= minCheckIntervalSeconds);
}

/**
 * Секунди → людський проміжок для тексту помилки («раз на годину»).
 *
 * Голі секунди в повідомленні читаються погано саме на free, де межа — 3600:
 * «від 3600 до 86400 секунд» вимагає ділити в умі рівно тоді, коли людина вже
 * зробила щось не так.
 */
export function formatInterval(seconds: number): string {
  if (seconds % 86_400 === 0) {
    const days = seconds / 86_400;
    return days === 1 ? "раз на добу" : `раз на ${days} діб`;
  }
  if (seconds % 3_600 === 0) {
    const hours = seconds / 3_600;
    return hours === 1 ? "раз на годину" : `раз на ${hours} год`;
  }
  if (seconds % 60 === 0) {
    return `раз на ${seconds / 60} хв`;
  }
  return `раз на ${seconds} с`;
}

const DIGITS_ONLY = /^\d+$/;
const PRICE_PATTERN = /^\d+([.,]\d{1,2})?$/;

/**
 * Виключні слова у формі — це багаторядкове поле: **одне слово чи фраза на
 * рядок**. Кома роздільником навмисно НЕ вважається.
 *
 * Спокуса розділяти ще й комами велика — так це виглядає в багатьох
 * конкурентів, — але тут вона коштувала б тихої втрати даних. Фраза з комою
 * («розбір, не на ходу») приїхала б із бекенду одним словом, форма розрізала б
 * її на два, і збереження змінило б фільтр, якого людина не чіпала. Перенос
 * рядка такої двозначності не має: бекенд згортає будь-які пробільні символи
 * всередині слова, тож слово з переносом звідти не приходить ніколи.
 *
 * Правила збігаються з `_validate_exclude_words` на бекенді
 * (`apps/api/app/schemas/filter.py`): обрізати, звести внутрішні пробіли,
 * нижній регістр, викинути порожні й повтори. Повторювати їх тут потрібно не
 * заради 422 — бекенд усе одно перевірить, — а щоб лічильник «скільки слів»
 * рахував те саме, що збережеться.
 */
export function parseExcludeWords(value: string): string[] {
  const seen = new Set<string>();
  const words: string[] = [];
  for (const line of value.split("\n")) {
    const word = line.trim().replace(/\s+/g, " ").toLowerCase();
    if (word === "" || seen.has(word)) {
      continue;
    }
    seen.add(word);
    words.push(word);
  }
  return words;
}

/** Зворотний бік `parseExcludeWords`: список із бекенду → вміст поля. */
export function formatExcludeWords(words: readonly string[] | undefined): string {
  return (words ?? []).join("\n");
}

/** Хоч одна буква або цифра — інакше після нормалізації слово порожнє (та сама перевірка, що в API). */
const EXCLUDE_WORD_PATTERN = /[\p{L}\p{N}_]/u;

/** Порожній рядок = «не задано». Інакше — додатний цілий ідентифікатор OLX. */
function optionalOlxId(label: string) {
  return z
    .string()
    .trim()
    .refine((value) => value === "" || DIGITS_ONLY.test(value), `${label}: тільки цифри`)
    .refine(
      (value) => value === "" || (Number(value) > 0 && Number.isSafeInteger(Number(value))),
      `${label}: має бути числом більшим за нуль`,
    )
    .transform((value) => (value === "" ? null : Number(value)));
}

/**
 * Радіус навколо міста, км. Порожній рядок = «не задано».
 *
 * Від `optionalOlxId` відрізняється двома речами, і обидві суттєві: `0`
 * допустимий (це «тільки моє місто»), а верхньої межі в OLX немає — досить
 * великий радіус вироджується в «уся Україна» (§3.6.2). Дробові OLX відхиляє
 * 400-кою, тому тільки цифри.
 */
function optionalDistance() {
  return z
    .string()
    .trim()
    .refine((value) => value === "" || DIGITS_ONLY.test(value), "Радіус: тільки цілі кілометри")
    .refine(
      (value) => value === "" || Number.isSafeInteger(Number(value)),
      "Радіус: завелике значення",
    )
    .transform((value) => (value === "" ? null : Number(value)));
}

/**
 * Порожній рядок = «не задано». Інакше — ціле число більше за нуль.
 *
 * Цілочисловий брат `optionalDecimal` (`lib/validation/decimal.ts`): та сама
 * форма «порожнє = `null` = дефолт сервісу», але без дробової частини й без
 * рядка на виході — на бекенді це звичайний `int`, а не `Decimal`, тож
 * округлювати тут нічого. Нуль відхиляється окремим повідомленням: у базі на
 * нього стоїть `CHECK (… > 0)`, і 422 замість підказки під полем був би
 * помилкою рівня «форма знала, але промовчала».
 */
function optionalPositiveInteger({
  label,
  max,
  tooBig,
}: {
  label: string;
  max: number;
  tooBig: string;
}) {
  return z
    .string()
    .trim()
    .refine((value) => value === "" || DIGITS_ONLY.test(value), `${label}: тільки цілі числа`)
    .refine(
      (value) => value === "" || Number(value) > 0,
      `${label}: має бути більшим за нуль — порожнє поле і є «як усюди»`,
    )
    .refine((value) => value === "" || Number(value) <= max, `${label}: ${tooBig}`)
    .transform((value) => (value === "" ? null : Number(value)));
}

function optionalPrice(label: string) {
  return z
    .string()
    .trim()
    .refine(
      (value) => value === "" || PRICE_PATTERN.test(value),
      `${label}: введіть число, наприклад 15000`,
    )
    .refine(
      (value) => value === "" || Number(value.replace(",", ".")) <= MAX_PRICE,
      `${label}: завелике значення`,
    )
    .transform((value) => (value === "" ? null : Number(value.replace(",", "."))));
}

/** Межа для числових категорійних фільтрів (площа, рік, пробіг). */
export const MAX_EXTRA_NUMBER = 1_000_000_000;

const NUMBER_PATTERN = /^\d+([.,]\d{1,3})?$/;

function toNumber(value: unknown): number | null {
  if (typeof value !== "string" || value.trim() === "" || !NUMBER_PATTERN.test(value.trim())) {
    return null;
  }
  return Number(value.trim().replace(",", "."));
}

/**
 * Динамічні поля категорії: ключ у `params` → значення.
 *
 * Схема навмисно **не знає довідника**: набір фільтрів залежить від категорії,
 * і повторювати його тут означало б тримати другий, завжди відсталий довідник.
 * Тому перевіряється лише те, що видно з самого ключа: межі діапазону
 * (`:from` / `:to`) мусять бути числами, і «від» не може бути більшим за «до».
 * Решту — існування фільтра в категорії й допустимість значення enum —
 * перевіряють OLX і бекенд (`app/services/filter_values.py`).
 */
const extrasSchema = z
  .record(z.string(), z.union([z.string(), z.array(z.string()), z.boolean()]))
  .superRefine((extras, ctx) => {
    for (const [key, value] of Object.entries(extras)) {
      if (!isRangeKey(key) || typeof value !== "string" || value.trim() === "") {
        continue;
      }
      const parsed = toNumber(value);
      if (parsed === null) {
        ctx.addIssue({ code: "custom", path: [key], message: "Введіть число, наприклад 100" });
      } else if (parsed > MAX_EXTRA_NUMBER) {
        ctx.addIssue({ code: "custom", path: [key], message: "Завелике значення" });
      }
    }

    for (const key of Object.keys(extras)) {
      if (!key.endsWith(RANGE_FROM)) {
        continue;
      }
      const name = key.slice(0, -RANGE_FROM.length);
      const from = toNumber(extras[key]);
      const to = toNumber(extras[`${name}${RANGE_TO}`]);
      if (from !== null && to !== null && from > to) {
        ctx.addIssue({
          code: "custom",
          path: [`${name}${RANGE_TO}`],
          message: "Значення «від» більше за «до»",
        });
      }
    }
  })
  .default({});

/**
 * Схема форми фільтра для людини з таким мінімальним інтервалом перевірки.
 *
 * Фабрика, а не константа, саме через `check_interval_seconds`: його нижня
 * межа — число полиці з `GET /me`, а не властивість форми (див.
 * `FALLBACK_MIN_CHECK_INTERVAL_SECONDS`). Решта меж справді константи — вони
 * однакові для всіх і повторюють `/openapi.json`.
 */
export function makeFilterFormSchema(minCheckIntervalSeconds: number) {
  return (
    z
      .object({
        name: z
          .string()
          .trim()
          .min(1, "Дайте фільтру назву — за нею ви впізнаєте його у списку")
          .max(NAME_MAX_LENGTH, `Назва задовга — максимум ${NAME_MAX_LENGTH} символів`),
        query: z
          .string()
          .trim()
          .max(QUERY_MAX_LENGTH, `Запит задовгий — максимум ${QUERY_MAX_LENGTH} символів`),
        // На вході — вміст `<textarea>`, на виході — готовий список для API.
        exclude_words: z
          .string()
          .transform(parseExcludeWords)
          .superRefine((words, ctx) => {
            if (words.length > MAX_EXCLUDE_WORDS) {
              ctx.addIssue({
                code: "custom",
                message: `Забагато виключних слів (${words.length}) — максимум ${MAX_EXCLUDE_WORDS}`,
              });
              return;
            }
            const tooLong = words.find((word) => word.length > MAX_EXCLUDE_WORD_LENGTH);
            if (tooLong !== undefined) {
              ctx.addIssue({
                code: "custom",
                message: `Виключне слово «${tooLong.slice(0, 20)}…» задовге — максимум ${MAX_EXCLUDE_WORD_LENGTH} символів`,
              });
              return;
            }
            const meaningless = words.find((word) => !EXCLUDE_WORD_PATTERN.test(word));
            if (meaningless !== undefined) {
              ctx.addIssue({
                code: "custom",
                message: `«${meaningless}» не містить жодної літери чи цифри — таке слово ні з чим не збіжиться`,
              });
            }
          }),
        category_id: optionalOlxId("Категорія"),
        region_id: optionalOlxId("Область"),
        city_id: optionalOlxId("Місто"),
        district_id: optionalOlxId("Район"),
        // Радіус — не ідентифікатор: `0` тут валідний і означає «без радіуса».
        distance: optionalDistance(),
        price_from: optionalPrice("Ціна від"),
        price_to: optionalPrice("Ціна до"),
        // Пороги «варте сповіщення» — не параметри пошуку: у `params` вони не
        // потрапляють (`formFieldsToParams` бере лише перелічені ключі), бо в OLX
        // такого поняття немає взагалі. Порожнє поле = `null` = дефолт сервісу.
        price_drop_min_percent: optionalDecimal({
          label: "Поріг у відсотках",
          max: MAX_PRICE_DROP_MIN_PERCENT,
          tooBig: `не більше ${MAX_PRICE_DROP_MIN_PERCENT} %`,
        }),
        price_drop_min_amount: optionalDecimal({
          label: "Поріг у грошах",
          max: MAX_PRICE_DROP_MIN_AMOUNT,
          tooBig: "завелике значення",
        }),
        // Так само не параметр пошуку: OLX сортує «найновіше» за часом підняття,
        // тож у голові видачі трапляються давні оголошення, які продавець щойно
        // підняв. Порожнє поле = `null` = дефолт сервісу.
        listing_max_age_days: optionalPositiveInteger({
          label: "Вік оголошення",
          max: MAX_LISTING_MAX_AGE_DAYS,
          tooBig: `не більше ${MAX_LISTING_MAX_AGE_DAYS} діб`,
        }),
        // Порожнє = «будь-яка валюта». Саме по собі це законний стан (фільтр без
        // цінових меж), але разом із межею воно двозначне — див. `.refine` нижче.
        currency: z.union([z.literal(""), z.enum(["UAH", "USD", "EUR"])]),
        // Мультивибір: OLX приймає масив (`filter_enum_state[0]`, `[1]`, …). Порожній
        // список — «без обмеження», тобто ключ `state` прибирається на виході.
        state: z.array(z.enum(["new", "used"])),
        // На відміну від стану — одиночний вибір: OLX відхиляє масив 400 (§3.5).
        owner_type: z.union([z.literal(""), z.enum(["private", "business"])]),
        // Рядком, бо саме так значення приходить із `<select>`; на виході — число.
        check_interval_seconds: z
          .string()
          .refine((value) => DIGITS_ONLY.test(value), "Оберіть, як часто перевіряти")
          .refine(
            (value) =>
              Number(value) >= minCheckIntervalSeconds &&
              Number(value) <= MAX_CHECK_INTERVAL_SECONDS,
            `Інтервал має бути від ${formatInterval(minCheckIntervalSeconds)} до ${formatInterval(MAX_CHECK_INTERVAL_SECONDS)}`,
          )
          .transform(Number),
        is_active: z.boolean(),
        extras: extrasSchema,
      })
      .refine(
        (values) =>
          values.price_from === null ||
          values.price_to === null ||
          values.price_from <= values.price_to,
        { message: "Ціна «від» більша за ціну «до»", path: ["price_to"] },
      )
      /**
       * 🔴 Межа ціни без валюти — двозначність, і вона коштувала живої скарги
       * «не отримав жодного оголошення» (задача #1057).
       *
       * Передісторія в двох реченнях. Друге джерело (AUTO.RIA) друкує ціну
       * двічі — у валюті продавця й у гривні, — і поки «будь-яка валюта»
       * означала «порівнюй із однією, яку виберемо ми», межа «до 60 000» без
       * валюти відсівала 69 карток із 70. Полагодили це на боці відсіву:
       * тепер «будь-яка» означає «підходить хоч в одній із валют, у яких
       * картка сама себе оцінила».
       *
       * Ця правка закриває **протилежний** бік тієї ж двозначності, який те
       * полагодження й відкрило: «до 60 000» без валюти тепер пропускає і
       * 57 000 $, і 57 000 €, і 57 000 ₴ — тобто людина, яка мала на увазі
       * долари й просто не торкнулась випадайки, отримує втричі ширшу видачу,
       * ніж очікувала. У коді відсіву це не лікується: там просто нема з чого
       * дізнатися, що саме людина мала на увазі. Спитати можна лише у формі.
       *
       * ⚠️ Правило свідомо лишається **лише у формі**. Бекенд
       * (`apps/api/app/schemas/filter.py`) суворішим не стає: там воно
       * закрило б API для того, що він раніше приймав, і зламало б уже
       * збережені записи. Тому фільтр без валюти, який лежить у базі,
       * читається, працює й відкривається на редагування як раніше — але
       * зберегти його форма попросить уже з валютою. На момент правки таких
       * записів у базі не було жодного (0 із 10 фільтрів мали хоч якусь
       * цінову межу), тож м'якший варіант — тихо підставляти дефолтну валюту —
       * не потрібен: він змінював би зміст чужого фільтра без прохання.
       */
      .refine(
        (values) =>
          (values.price_from === null && values.price_to === null) || values.currency !== "",
        {
          message: "Оберіть валюту — інакше межа означатиме і гривні, і долари, і євро",
          path: ["currency"],
        },
      )
      .refine(
        (values) =>
          values.query !== "" ||
          values.category_id !== null ||
          values.region_id !== null ||
          values.city_id !== null,
        {
          message:
            "Заповніть хоча б пошуковий запит, категорію, область або місто — інакше фільтр охопить усе OLX",
          path: ["query"],
        },
      )
      // Те саме правило, що й на бекенді (`FilterParams._check_district_needs_city`):
      // район без міста OLX не розуміє, а форма й так не дає його обрати — але в
      // дію можуть прилетіти будь-які дані, тож перевірка потрібна й тут.
      .refine((values) => values.district_id === null || values.city_id !== null, {
        message: "Район можна вказати лише разом із містом",
        path: ["district_id"],
      })
      // Те саме правило, що й на бекенді (`FilterParams._check_distance_needs_city`):
      // радіус без міста OLX відхиляє 400-кою, і область як якір не годиться
      // (§3.6.3). `0` пропускаємо — це «без радіуса», ключ на виході зникає.
      .refine((values) => !values.distance || values.city_id !== null, {
        message: "Радіус працює лише разом із містом — оберіть місто",
        path: ["distance"],
      })
  );
}

/**
 * Схема із запасним мінімумом — для місць, які числа полиці не знають.
 *
 * ⚠️ Це **не** «схема за замовчуванням» для форми: там мінімум приходить із
 * `/me`. Годиться там, де перевіряється щось інше (форма поза межами полиці)
 * або де потрібен лише тип.
 */
export const filterFormSchema = makeFilterFormSchema(FALLBACK_MIN_CHECK_INTERVAL_SECONDS);

export type FilterFormSchema = ReturnType<typeof makeFilterFormSchema>;
export type FilterFormInput = z.input<FilterFormSchema>;
export type FilterFormValues = z.output<FilterFormSchema>;
