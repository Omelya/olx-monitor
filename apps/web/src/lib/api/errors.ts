/**
 * Розбір конверта помилок бекенду в те, що можна показати людині.
 *
 * API завжди відповідає одним і тим самим конвертом (див. `app/core/errors.py`):
 *
 * ```json
 * {"error": {"code": "filter_not_found", "message": "Фільтр не знайдено", "details": [...]}}
 * ```
 *
 * `message` уже українською, тож здебільшого його достатньо. Окремо
 * розкладаються `details` — вони прив'язані до полів (`params.price_to`), і форма
 * має підсвітити саме те поле, а не показати загальний текст угорі.
 */

import type { ErrorResponse } from "./types";

/** Помилки по полях: `"params.price_to" → "Ціна від не може бути більшою за ціну до"`. */
export type FieldErrors = Record<string, string>;

export interface ApiFailure {
  /** HTTP-статус; `0` — до бекенду взагалі не достукалися. */
  status: number;
  /** Машиночитний код із конверта — на нього можна робити `switch`. */
  code: string;
  /** Текст для людини, українською. */
  message: string;
  fieldErrors: FieldErrors;
  /**
   * Секунди із заголовка `Retry-After` — тільки для 429.
   *
   * У тілі відповіді його немає: бекенд віддає його заголовком
   * (`app/core/rate_limit.py`), тож заповнюється він там, де під рукою є сама
   * `Response`. Без нього «забагато спроб» довелося б показувати без єдиного,
   * що людині справді потрібно, — коли можна повторити.
   */
  retryAfter?: number;
}

/** `Retry-After` у секундах. Дата замість числа й будь-яке сміття — `undefined`. */
export function parseRetryAfter(header: string | null): number | undefined {
  if (!header) {
    return undefined;
  }
  const seconds = Number(header);
  return Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds) : undefined;
}

const NETWORK_FAILURE_MESSAGE =
  "Не вдалося зв'язатися із сервером. Перевірте з'єднання і спробуйте ще раз.";
const UNKNOWN_FAILURE_MESSAGE = "Щось пішло не так. Спробуйте ще раз.";

function isErrorEnvelope(value: unknown): value is ErrorResponse {
  if (typeof value !== "object" || value === null || !("error" in value)) {
    return false;
  }
  const { error } = value as { error: unknown };
  return typeof error === "object" && error !== null && "message" in error;
}

/**
 * Відповідь бекенду (або що завгодно, що приїхало замість неї) → `ApiFailure`.
 *
 * `body` — це `error` з результату openapi-fetch. Він типізований конвертом, але
 * приходить `unknown`, коли бекенд віддав, наприклад, HTML від проксі.
 */
export function toApiFailure(status: number, body: unknown): ApiFailure {
  if (!isErrorEnvelope(body)) {
    return {
      status,
      code: "unknown_error",
      message: status === 0 ? NETWORK_FAILURE_MESSAGE : UNKNOWN_FAILURE_MESSAGE,
      fieldErrors: {},
    };
  }

  const { code, message, details } = body.error;
  const fieldErrors: FieldErrors = {};
  for (const detail of details ?? []) {
    if (detail.field) {
      // Перше повідомлення на поле: два рядки під одним інпутом читати важче,
      // ніж один, а Pydantic зазвичай і віддає їх за спаданням важливості.
      fieldErrors[detail.field] ??= detail.message;
    }
  }

  return { status, code, message, fieldErrors };
}

/** Мережевий збій: до бекенду не достукалися взагалі. */
export function networkFailure(error: unknown): ApiFailure {
  return {
    status: 0,
    code: "network_error",
    message: NETWORK_FAILURE_MESSAGE,
    fieldErrors: {},
    ...(process.env.NODE_ENV === "development" && error instanceof Error
      ? { message: `${NETWORK_FAILURE_MESSAGE} (${error.message})` }
      : {}),
  };
}
