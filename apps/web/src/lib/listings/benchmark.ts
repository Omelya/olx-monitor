import { formatMoney, formatPrice, plural } from "@/lib/format";
import type { BenchmarkVerdict, PriceBenchmarkRead, SegmentScope } from "@/lib/api/types";

/**
 * Бенчмарк ціни в рядок для людини — без жодного згладжування.
 *
 * ## Чому текст збирається тут, а не в JSX
 *
 * Рівно з тієї ж причини, що й у `lib/notifications/retention.ts`: складання
 * речення — це логіка, і вона мусить бути під тестом. Юніт-тести тут ходять
 * через `node --test` і React не піднімають (`test/resolve-alias.mjs`), тож
 * усе, що можна перевірити, має жити в чистому модулі. Компонент
 * (`components/history/price-benchmark.tsx`) лишається розкладкою.
 *
 * ## 🔴 Чого тут не буде ніколи
 *
 * **Однієї цифри замість двох меж.** Контракт
 * (`apps/api/app/schemas/price_benchmark.py`) віддає медіану двома межами
 * навмисно: у сховищі лежить гістограма кошиків, і медіана відома з точністю
 * до кошика `[median_low, median_high)`. `(low + high) / 2` виглядало б
 * точніше, ніж дані насправді дозволяють, — це було б твердження про ринок,
 * якого сервіс не робив. Тому середини тут немає, і тест на це є.
 *
 * **Прочерку замість «і вище».** `median_high: null` — це не «даних немає», а
 * останній кошик шкали, у якого просто немає стелі. Прочерк читався б як
 * дірка в даних.
 *
 * **Порожнечі замість `unknown`.** `unknown` — названа відповідь: «замало
 * оголошень, щоб порівнювати», з `listings: 0` і `scope: null`. Нуль тут був
 * би числом, тобто твердженням про ринок; сховати блок означало б сказати
 * «ціна нормальна» мовчанням. Тому блок показується завжди, просто без чисел.
 *
 * ## ⚠️ Чому `scope` не декоративний
 *
 * «Типова ціна в цьому місті» і «типова ціна по всій Україні» — різні за
 * вагою твердження. Надрукувати їх однаково означало б ввести в оману, тому
 * зріз входить у саме речення, а не в дрібний підпис збоку.
 */

/** Готові шматки бенчмарку для показу. `range: null` — коли порівнювати нема з чим. */
export interface BenchmarkText {
  /** Заголовний вердикт: «Дешевше за типову», «Ціна в межах типової»… */
  headline: string;
  /**
   * Речення про типову ціну зі зрізом: «зазвичай 24 000 – 32 000 грн у цій
   * категорії в цьому місті». `null` при `unknown` — чисел там немає навмисно.
   */
  range: string | null;
  /** Чим підкріплено: «за 214 оголошеннями за 30 днів». `null` при `unknown`. */
  basis: string | null;
  /** Тон блока — той самий словник, що й у решті інтерфейсу. */
  tone: BenchmarkTone;
}

export type BenchmarkTone = "below" | "within" | "above" | "unknown";

/**
 * Заголовок під кожен вердикт.
 *
 * `Record<BenchmarkVerdict, …>`, а не `satisfies`: перелік мусить бути
 * **повним**. Новий член об'єднання у схемі має ламати збірку тут, а не тихо
 * провалюватися в `default` і показуватися як щось інше — рівно та помилка,
 * що вже сталася з `archived` у `lib/listings/status.ts` і в дозволених
 * статусах `lib/notifications/params.ts`.
 */
const VERDICT_HEADLINES: Record<BenchmarkVerdict, string> = {
  below: "Дешевше за типову",
  within: "Ціна в межах типової",
  above: "Дорожче за типову",
  unknown: "Порівняти нема з чим",
};

/**
 * Як назвати зріз усередині речення.
 *
 * Формулювання навмисно різняться словами, а не лише останнім іменником:
 * «у цій категорії в цьому місті» проти «у цій категорії по всій Україні»
 * читаються як різні за вагою твердження навіть побіжним поглядом.
 *
 * Назви міста й області тут немає, бо їх немає й у відповіді: контракт віддає
 * лише ширину зрізу (`SegmentScope`), а не сам сегмент. Вигадувати «у Києві» з
 * міста оголошення було б припущенням — зріз міг братися і по іншому місту.
 */
const SCOPE_PHRASES: Record<SegmentScope, string> = {
  city: "у цій категорії в цьому місті",
  region: "у цій категорії в цій області",
  country: "у цій категорії по всій Україні",
};

/**
 * Межа кошика числом — з тих двох форм, у яких вона приїжджає.
 *
 * `null` на всьому, з чого числа не вийде: немає значення, порожній рядок,
 * не число. Поріг той самий, що в `formatMoney`, — щоб межа і її ж
 * форматування не розходилися в тому, що вважати відсутнім.
 */
function toAmount(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const amount = Number(value);
  return Number.isNaN(amount) ? null : amount;
}

/** Тонке нерозривне тире між межами — щоб діапазон не переносився навпіл. */
const RANGE_DASH = " – ";

/**
 * Дві межі кошика рядком — або «від N і вище», коли стелі немає.
 *
 * Знак валюти ставиться **один раз**, у кінці: «24 000 – 32 000 грн». Нижня
 * межа тому йде через `formatPrice` (саме число), а верхня — через
 * `formatMoney`, яка вже додає знак.
 *
 * `null` повертається лише тоді, коли нижньої межі немає взагалі, тобто при
 * `unknown`. Верхньої може не бути й при звичайній відповіді — це «і вище».
 *
 * ⚠️ **Межі приймаються і числом, і рядком, і це не недбалість типів.** Той
 * самий кошик приїжджає в двох контрактах у двох формах: `PriceBenchmarkRead`
 * (сторінка оголошення) віддає `number`, а `NotificationCheapPrice` (картка
 * історії) — `string`, бо в події це `Decimal`, який Pydantic серіалізує
 * рядком без округлення через double. Розбір рядка живе тут, а не у другому
 * форматувальнику поруч: два місця, що друкують один факт, розходяться —
 * рівно та хвороба, від якої лікувала місія 77.
 */
export function formatBenchmarkRange(
  medianLow: string | number | null | undefined,
  medianHigh: string | number | null | undefined,
  currency: string | null | undefined,
): string | null {
  const low = toAmount(medianLow);
  if (low === null) {
    return null;
  }
  if (medianHigh === null || medianHigh === undefined || medianHigh === "") {
    // 🔴 Останній кошик шкали: стелі немає. Прочерк тут читався б як «даних
    // немає», хоча дані є — просто зверху вони не обмежені.
    const lowMoney = formatMoney(low, currency);
    return lowMoney === null ? null : `від ${lowMoney} і вище`;
  }
  const high = formatMoney(medianHigh, currency);
  if (high === null) {
    return null;
  }
  // 🔴 Обидві межі друкуються як є. Середини кошика тут немає й бути не може.
  return `${formatPrice(low)}${RANGE_DASH}${high}`;
}

/**
 * «за 214 оголошеннями за 30 днів» — те, чим підкріплене твердження.
 *
 * ⚠️ Число оголошень друкується завжди й повністю. Відповідь по 214 і по 31
 * оголошенні виглядають однаково, якщо число сховати, — а важать по-різному.
 *
 * Орудний відмінок: «за 1 оголошенням», «за 2 оголошеннями» — далі форма вже
 * не змінюється, тому в `plural` дві останні гілки однакові.
 */
export function formatBenchmarkBasis(listings: number, windowDays: number): string {
  const items = plural(listings, "оголошенням", "оголошеннями", "оголошеннями");
  const days = plural(windowDays, "день", "дні", "днів");
  return `за ${listings} ${items} за ${windowDays} ${days}`;
}

/**
 * Уся відповідь — у шматки тексту для блока на сторінці.
 *
 * `unknown` і будь-яка відповідь без нижньої межі дають `range: null` і
 * `basis: null`: чисел там немає, і підставляти нуль замість них не можна.
 */
export function benchmarkText(benchmark: PriceBenchmarkRead): BenchmarkText {
  const range = formatBenchmarkRange(
    benchmark.median_low,
    benchmark.median_high,
    benchmark.currency,
  );
  if (benchmark.verdict === "unknown" || range === null) {
    return {
      headline: VERDICT_HEADLINES.unknown,
      range: null,
      basis: null,
      tone: "unknown",
    };
  }

  const scope = benchmark.scope ?? null;
  // ⚠️ Зріз показується завжди. Якщо його раптом немає при відомому діапазоні
  // (контракт такого не обіцяє), краще промовчати про широту, ніж збрехати.
  const scopePhrase = scope === null ? null : SCOPE_PHRASES[scope];
  const sentence = scopePhrase === null ? `зазвичай ${range}` : `зазвичай ${range} ${scopePhrase}`;

  return {
    headline: VERDICT_HEADLINES[benchmark.verdict],
    range: sentence,
    basis: formatBenchmarkBasis(benchmark.listings, benchmark.window_days),
    tone: benchmark.verdict,
  };
}

/**
 * Чи можна взагалі показувати вердикт.
 *
 * ⚠️ **Договірна ціна (`price: null`) — окремий випадок.** Діапазон показати
 * можна й треба (він від ціни оголошення не залежить), а вердикт — ні:
 * порівнювати нема чого. Сервіс у цьому разі й так віддає `unknown`, але
 * покладатися на це самою лише вірою не варто — блок мусить лишитися чесним
 * навіть якщо контракт колись почне рахувати діапазон і без ціни.
 */
export function hasComparablePrice(benchmark: PriceBenchmarkRead): boolean {
  return benchmark.price !== null && benchmark.price !== undefined && benchmark.price !== "";
}
