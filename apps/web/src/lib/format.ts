/** Форматування дат, інтервалів і цін українською. */

/**
 * Часовий пояс прибитий цвяхами навмисно. Сервер у контейнері живе в UTC,
 * браузер — у поясі користувача; якби формат залежав від середовища, SSR і
 * гідратація давали б різні рядки. Сервіс український, тому Київ.
 */
const TIME_ZONE = "Europe/Kyiv";

const dateTimeFormatter = new Intl.DateTimeFormat("uk-UA", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  timeZone: TIME_ZONE,
});

/**
 * Те саме, але з роком: «14 лист. 2025 р., 09:12».
 *
 * Рік у форматі з'являється лише для дат поза поточним роком. Дописувати його
 * завжди означало б повторювати «2026 р.» у кожному рядку стрічки, де майже всі
 * оголошення — цьогорічні; не дописувати ніколи (як було) означає, що «14 лист.,
 * 09:12» у стрічці з піврічною історією не відрізнити від торішнього.
 */
const dateTimeWithYearFormatter = new Intl.DateTimeFormat("uk-UA", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  timeZone: TIME_ZONE,
});

/**
 * Дата без часу: «26 вер.», «14 лист. 2025 р.».
 *
 * Для рядів, де подія датується днем, а не хвилиною, — пробіг правлять раз на
 * тижні, і «14:17» у такому рядку створює точність, якої в даних немає.
 * Рік — за тим самим правилом, що й у форматах із часом (див. вище).
 */
const dateFormatter = new Intl.DateTimeFormat("uk-UA", {
  day: "numeric",
  month: "short",
  timeZone: TIME_ZONE,
});

const dateWithYearFormatter = new Intl.DateTimeFormat("uk-UA", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: TIME_ZONE,
});

/** Рік у поясі сервісу, а не в поясі середовища: `getFullYear()` тут збрехав би. */
const yearFormatter = new Intl.DateTimeFormat("uk-UA", {
  year: "numeric",
  timeZone: TIME_ZONE,
});

const relativeFormatter = new Intl.RelativeTimeFormat("uk-UA", { numeric: "auto" });

/**
 * Абсолютна дата з часом. Рік показуємо, тільки якщо дата не з поточного року
 * (`now` параметром — щоб це можна було перевірити тестом, не чіпаючи годинник).
 */
export function formatDateTime(iso: string, now: number = Date.now()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  const sameYear = yearFormatter.format(date) === yearFormatter.format(new Date(now));
  return sameYear ? dateTimeFormatter.format(date) : dateTimeWithYearFormatter.format(date);
}

/** Дата без часу; рік — лише для дат поза поточним роком (як `formatDateTime`). */
export function formatDate(iso: string, now: number = Date.now()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  const sameYear = yearFormatter.format(date) === yearFormatter.format(new Date(now));
  return sameYear ? dateFormatter.format(date) : dateWithYearFormatter.format(date);
}

/** Повна дата з роком завжди — для підказки, де місця вистачає і здогадок бути не має. */
export function formatDateTimeFull(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "—" : dateTimeWithYearFormatter.format(date);
}

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** «щойно», «5 хвилин тому», «2 дні тому». Понад тиждень — уже абсолютна дата. */
export function formatRelativeTime(iso: string, now: number = Date.now()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  const seconds = Math.round((date.getTime() - now) / 1000);
  const magnitude = Math.abs(seconds);

  if (magnitude < MINUTE) {
    return "щойно";
  }
  if (magnitude < HOUR) {
    return relativeFormatter.format(Math.round(seconds / MINUTE), "minute");
  }
  if (magnitude < DAY) {
    return relativeFormatter.format(Math.round(seconds / HOUR), "hour");
  }
  if (magnitude < 7 * DAY) {
    return relativeFormatter.format(Math.round(seconds / DAY), "day");
  }
  return formatDateTime(iso, now);
}

/** 300 → «кожні 5 хвилин». Слова відмінюються, бо «кожні 1 годину» читати боляче. */
export function formatCheckInterval(seconds: number): string {
  if (seconds % DAY === 0) {
    const days = seconds / DAY;
    return days === 1 ? "раз на добу" : `кожні ${days} доби`;
  }
  if (seconds % HOUR === 0) {
    const hours = seconds / HOUR;
    return hours === 1
      ? "щогодини"
      : `кожні ${hours} ${plural(hours, "годину", "години", "годин")}`;
  }
  const minutes = Math.round(seconds / MINUTE);
  return `кожні ${minutes} ${plural(minutes, "хвилину", "хвилини", "хвилин")}`;
}

/** Українські форми множини: 1 хвилина, 2 хвилини, 5 хвилин. */
export function plural(count: number, one: string, few: string, many: string): string {
  const mod100 = count % 100;
  if (mod100 >= 11 && mod100 <= 14) {
    return many;
  }
  switch (count % 10) {
    case 1:
      return one;
    case 2:
    case 3:
    case 4:
      return few;
    default:
      return many;
  }
}

const priceFormatter = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 2 });

export function formatPrice(value: number): string {
  return priceFormatter.format(value);
}

const CURRENCY_SIGNS: Record<string, string> = { UAH: "грн", USD: "$", EUR: "€" };

/**
 * «25 000 грн» із того, як гроші приходять з API.
 *
 * Ціна там — **рядок**, а не число: у базі це `numeric`, і Pydantic серіалізує
 * його точно, без округлення через double. Для показу число все одно потрібне,
 * тож розбір живе тут, а не розповзається по компонентах.
 *
 * `null` замість «0» чи «—», коли ціни немає: як саме позначити «ціну не
 * вказано», вирішує той, хто показує.
 */
export function formatMoney(
  value: string | number | null | undefined,
  currency?: string | null,
): string | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const amount = Number(value);
  if (Number.isNaN(amount)) {
    return null;
  }
  const sign = currency ? (CURRENCY_SIGNS[currency] ?? currency) : null;
  // Нерозривний пробіл — щоб «25 000 грн» не переносилося посеред числа.
  return sign ? `${priceFormatter.format(amount)} ${sign}` : priceFormatter.format(amount);
}

/** Куди поїхала ціна: `null` — порівняти неможливо (немає однієї з них або різні валюти). */
export function priceDirection(
  before: string | number | null | undefined,
  after: string | number | null | undefined,
  currencyBefore?: string | null,
  currencyAfter?: string | null,
): "up" | "down" | null {
  if (before === null || before === undefined || after === null || after === undefined) {
    return null;
  }
  if (currencyBefore !== currencyAfter) {
    return null;
  }
  const from = Number(before);
  const to = Number(after);
  if (Number.isNaN(from) || Number.isNaN(to) || from === to) {
    return null;
  }
  return to > from ? "up" : "down";
}
