/**
 * Відмова бекенду на стеження — у те, що варто сказати людині.
 *
 * ## Чому це окремий модуль, а не `toast.error(result.message)`
 *
 * Бекенд свідомо розвів причини на **машиночитні коди** (`app/api/routes/watches.py`,
 * `app/services/watches.py`): «ви скопіювали сторінку пошуку», «це польський
 * OLX» і «оголошення вже зняли» — різні помилки з різними порадами. Злити їх
 * у спільне «Не вдалося створити стеження» означало б викинути всю цю роботу
 * на бекенді й лишити людину гадати, що саме виправляти.
 *
 * Тому рішення приймається **за `code`**, а не за текстом повідомлення: текст
 * бекенду може змінитися чи бути перекладеним, код — це контракт.
 *
 * ## Три речі, які розрізняє `tone`
 *
 * Інтонація тут — не косметика, а те, чи людина зрозуміє, чи вона щось
 * зламала. Прецедент у проєкті вже є: `filter-warnings.tsx` і
 * `failure: "no_channel"` в історії — приглушена врізка там, де людина ні до
 * чого; червоне — лише там, де треба виправити введене.
 *
 * * `field` — помилка **в тому, що ввели**: посилання не те. Червоне, і
 *   осідає під самим полем, а не банером угорі.
 * * `form` — ввели правильно, але зробити не можна: дубль, ліміт, оголошення
 *   вже зняте. Червоне, але банером: поле виправляти нема сенсу.
 * * `notice` — **людина не винна взагалі**: OLX мовчить (503) або ми самі
 *   попросили зачекати (429). Приглушена врізка з порадою спробувати пізніше:
 *   червоне тут брехало б, що зламали щось ми або вона.
 *
 * ## Модуль навмисно чистий
 *
 * Ні React, ні `server-only`, ні мережі — щоб його можна було перевірити
 * юніт-тестом (`test/watch-errors.test.ts`); саме на цій межі в репозиторії
 * проходить лінія між юніт-тестами й e2e (`test/resolve-alias.mjs`).
 */

/** Куди й яким тоном показати відмову. */
export type WatchErrorTone = "field" | "form" | "notice";

export interface WatchErrorCopy {
  tone: WatchErrorTone;
  /** Головний рядок — що сталося, людською мовою. */
  message: string;
  /** Другий рядок: що з цим робити. `undefined` — порада не потрібна. */
  hint?: string;
  /**
   * Id наявного стеження для `watch_already_exists` — щоб дати посилання
   * «відкрити наявне» замість глухого кута.
   */
  existingWatchId?: number;
}

/** Приклад правильного посилання. Найчастіша помилка — сторінка пошуку замість оголошення. */
export const OFFER_LINK_EXAMPLE = "https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID10X2ds.html";

/**
 * Скільки чекати після 429, словами.
 *
 * `Retry-After` бекенд віддає в секундах (`app/core/rate_limit.py`), але
 * «спробуйте за 3600 секунд» — це не те, що людина може використати.
 */
export function formatRetryAfter(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "за хвилину";
  }
  if (seconds < 90) {
    return "за хвилину";
  }
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) {
    return `через ${minutes} ${plural(minutes, "хвилину", "хвилини", "хвилин")}`;
  }
  const hours = Math.ceil(minutes / 60);
  return `через ${hours} ${plural(hours, "годину", "години", "годин")}`;
}

/** Українські форми множини. Дубль `lib/format.ts` не тягнемо: там уже є, але цей модуль тримаємо чистим від зайвих зв'язків. */
function plural(count: number, one: string, few: string, many: string): string {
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

/**
 * Розбір посилання (422) — п'ять причин, і кожна лікується інакше.
 *
 * Усі вони `tone: "field"`: людина вставила не те, і виправляти треба саме
 * вміст поля. Розбір на бекенді офлайновий (`app/olx/links.py`), тож ці
 * помилки приходять миттєво й без походу в OLX.
 */
const LINK_ERRORS: Record<string, WatchErrorCopy> = {
  olx_link_not_an_offer: {
    tone: "field",
    message: "Це посилання на сторінку пошуку або категорію, а не на оголошення.",
    hint: `Відкрийте саме оголошення й скопіюйте адресу — вона виглядає так: ${OFFER_LINK_EXAMPLE}`,
  },
  olx_link_foreign_country: {
    tone: "field",
    message: "Це OLX іншої країни — ми працюємо лише з olx.ua.",
    hint: "Знайдіть це оголошення на olx.ua і скопіюйте посилання звідти.",
  },
  olx_link_not_olx: {
    tone: "field",
    message: "Це посилання не на OLX.",
    hint: "Потрібна адреса оголошення з olx.ua.",
  },
  olx_link_bad_code: {
    tone: "field",
    message: "Посилання пошкоджене — не вдалося прочитати код оголошення.",
    hint: "Скопіюйте адресу ще раз, повністю й без правок.",
  },
  olx_link_empty: {
    tone: "field",
    message: "Вставте посилання на оголошення.",
  },
};

/** Відмова бекенду, звужена до того, що потрібно для вибору тексту. */
export interface WatchFailureInput {
  status: number;
  code: string;
  message: string;
  /** `details` бекенду: id наявного стеження приїжджає як `watch_id`. */
  fieldErrors?: Record<string, string>;
  /** Секунди із заголовка `Retry-After` — тільки для 429. */
  retryAfter?: number;
}

/**
 * Відмова бекенду → текст і тон.
 *
 * Порядок перевірок — від найконкретнішого: спочатку коди, які несуть власну
 * пораду, і лише потім статуси. Невідомий код падає на `message` бекенду —
 * він уже українською, і показати його чесніше, ніж вигадати своє
 * «щось пішло не так».
 */
export function watchErrorCopy(failure: WatchFailureInput): WatchErrorCopy {
  const link = LINK_ERRORS[failure.code];
  if (link) {
    return link;
  }

  switch (failure.code) {
    case "watch_listing_gone":
      return {
        tone: "form",
        message: "Це оголошення вже зняте з OLX — стежити за ним нема сенсу.",
        hint: "Якщо продавець опублікує його заново, воно отримає нову адресу.",
      };
    case "watch_listing_not_found":
      return {
        tone: "field",
        message: "OLX не знає такого оголошення.",
        hint: "Перевірте посилання — можливо, воно скопійоване не повністю.",
      };
    case "watch_already_exists":
      return {
        tone: "form",
        message: "Ви вже стежите за цим оголошенням.",
        existingWatchId: parseWatchId(failure.fieldErrors?.watch_id),
      };
    case "watch_limit_reached":
      return {
        tone: "form",
        message: "Досягнуто межі активних стежень.",
        hint: "Вимкніть або видаліть якесь зі стежень у списку — і спробуйте ще раз.",
      };
    case "watch_no_notifications":
      return {
        tone: "form",
        message: "Оберіть хоча б один пункт, про який сповіщати.",
        hint: "Стеження, яке мовчить про все, не мало б сенсу.",
      };
    case "watch_deleted":
      return {
        tone: "form",
        message: "Оголошення видалено з OLX назавжди — налаштування вже не змінити.",
        hint: "Таке стеження можна лише вимкнути або видалити.",
      };
  }

  // 503 — не наша поломка й не помилка людини: мовчить чужий API. Саме тому
  // приглушено, а не червоним, і з конкретною порадою замість «спробуйте ще».
  if (failure.status === 503) {
    return {
      tone: "notice",
      message: "OLX зараз не відповідає — створити стеження не вдалося.",
      hint: "Спробуйте за хвилину: ваші дані ми не втратили, просто мовчить сам OLX.",
    };
  }

  if (failure.status === 429) {
    return {
      tone: "notice",
      message: "Забагато спроб поспіль.",
      hint: `Спробуйте ${formatRetryAfter(failure.retryAfter ?? 0)} — кожне стеження коштує окремого запиту в OLX.`,
    };
  }

  return { tone: "form", message: failure.message };
}

/** `details` несуть id рядком — числом воно стає тут, і тільки якщо це справді число. */
function parseWatchId(value: string | undefined): number | undefined {
  if (value === undefined) {
    return undefined;
  }
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : undefined;
}
