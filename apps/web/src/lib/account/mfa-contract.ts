/**
 * Типи розділу 2FA — окремо від самих дій.
 *
 * Файл існує через жорстке правило Next.js: із модуля з `"use server"` можна
 * експортувати **тільки асинхронні функції**. Тип, оголошений поруч із
 * Server Action, зламав би збірку — тож форми, які бачить інтерфейс, живуть
 * тут, а `./mfa-actions.ts` їх імпортує. Побічний ефект приємний і той самий,
 * що в `lib/auth/profile.ts`: модуль чистий, тобто розкладку відповіді можна
 * перевіряти через `node --test`, без мережі й без Next.
 */

/** Стан 2FA — те, що показує розділ налаштувань. */
export interface MfaStatus {
  enabled: boolean;
  /** Є незавершене підключення: секрет згенеровано, код ще не введено. */
  setupStarted: boolean;
  recoveryCodesLeft: number;
  /** Коли увімкнули (ISO, UTC); `null` — не увімкнена. */
  confirmedAt: string | null;
}

/** Секрет підключення — те, з чого малюється QR. */
export interface MfaSetup {
  /** Base32 для ручного вводу, якщо камери немає. */
  secret: string;
  /** `otpauth://`-URI: з нього фронтенд малює QR (`lib/mfa/qr.ts`). */
  provisioningUri: string;
}

/** Поле форми, під яким показати помилку (решта йде загальним текстом угорі). */
export type MfaField = "code" | "currentPassword";

/** Помилка дії у вигляді, придатному для форми. */
export type MfaFailure = { ok: false; code: string; message: string; field?: MfaField };

export type MfaStatusResult = { ok: true; status: MfaStatus } | MfaFailure;
export type MfaSetupResult = { ok: true; setup: MfaSetup } | MfaFailure;
export type MfaCodesResult = { ok: true; codes: string[] } | MfaFailure;
export type MfaDisableResult = { ok: true } | MfaFailure;

/**
 * `MfaStatusRead` із API → стан для інтерфейсу.
 *
 * Розкладка живе тут, а не в двох місцях (Server Action і рендер сторінки),
 * бо читають цей стан обидва шляхи: `lib/auth/mfa.ts` під час рендеру й
 * `readMfaStatusAction()` після дій. Дві копії розійшлися б мовчки — і
 * найдорожче саме на `enabled`, який відповідає на питання «чи є в людини
 * другий фактор».
 */
export function toMfaStatus(read: {
  enabled: boolean;
  setup_started: boolean;
  recovery_codes_left: number;
  confirmed_at?: string | null;
}): MfaStatus {
  return {
    enabled: read.enabled,
    setupStarted: read.setup_started,
    recoveryCodesLeft: read.recovery_codes_left,
    confirmedAt: read.confirmed_at ?? null,
  };
}
