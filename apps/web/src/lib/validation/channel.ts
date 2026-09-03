import { z } from "zod";

/**
 * Валідація адреси для каналу «пошта».
 *
 * Дублює перевірку бекенду свідомо — з тієї ж причини, що й у формах входу
 * (`lib/validation/auth.ts`): без неї форма мовчки відправляла б завідомо
 * невалідну адресу й показувала помилку лише після мережевого запиту, а тут
 * ціна такої відправки ще й вища — це лист, який поїде в нікуди.
 */
export const emailChannelSchema = z.object({
  email: z
    .string()
    .trim()
    .min(1, "Введіть адресу")
    .pipe(z.email("Схоже на помилку в адресі — перевірте email"))
    .transform((value) => value.toLowerCase()),
});

export type EmailChannelInput = z.input<typeof emailChannelSchema>;
export type EmailChannelValues = z.output<typeof emailChannelSchema>;

/**
 * Валідація адреси приймача для каналу «вебхук».
 *
 * Дублює рівно ту частину `app/webhook/url.py::validate_url`, яку видно з
 * браузера, — і жодним рядком більше. Це важлива межа: перевірка хоста на
 * бекенді питає **DNS** (`assert_public_host`), а клієнт цього не вміє й
 * ніколи не вмітиме. Тому «адреса веде у внутрішню мережу» лишається
 * відповіддю API (`webhook_url_private_host`), і форма показує її під полем,
 * а не вгадує наперед.
 *
 * Тут ловиться тільки те, що видно з самого рядка й дає 422 гарантовано:
 * порожньо, не розбирається як URL, схема не `https`. Сенс — не дублювати
 * бекенд, а не гнати запит, відповідь на який відома заздалегідь.
 *
 * ⚠️ `http://` тут заборонено **завжди**, хоча бекенд зі стендовим
 * `WEBHOOK_ALLOW_HTTP=true` його приймає. Клієнт про цю ручку не знає (вона не
 * виходить назовні), і з двох помилок краща та, що зайве сувора на локальному
 * стенді, ніж та, що мовчки пускає незашифроване тіло в проді.
 */
export const webhookChannelSchema = z.object({
  url: z
    .string()
    .trim()
    .min(1, "Введіть адресу приймача")
    // Фрагмент бекенд однаково зріже (`urlunsplit` з порожнім `fragment`),
    // тож зрізаємо і тут — інакше поле показувало б одне, а збереглося б інше.
    .transform((value) => value.replace(/#.*$/, ""))
    .refine(
      isAbsoluteHttpUrl,
      "Це не схоже на повну адресу — потрібен вигляд https://example.com/hook",
    )
    .refine(isHttps, "Адреса вебхука має починатися з https://"),
});

/** Чи розбирається рядок як абсолютний URL із непорожнім хостом. */
function isAbsoluteHttpUrl(value: string): boolean {
  const parsed = parseUrl(value);
  return parsed !== null && parsed.hostname.length > 0;
}

/** Чи це саме `https://`. Схему беремо з розбору, а не з `startsWith`. */
function isHttps(value: string): boolean {
  const parsed = parseUrl(value);
  // Нерозбірливий рядок уже позначив `isAbsoluteHttpUrl` — тут мовчимо, щоб
  // під полем не з'явилися дві помилки про одне й те саме.
  return parsed === null || parsed.protocol === "https:";
}

function parseUrl(value: string): URL | null {
  try {
    return new URL(value);
  } catch {
    return null;
  }
}

export type WebhookChannelInput = z.input<typeof webhookChannelSchema>;
export type WebhookChannelValues = z.output<typeof webhookChannelSchema>;
