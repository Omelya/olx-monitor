import { z } from "zod";

/**
 * Валідація форм другого фактора.
 *
 * 🔴 **Формат коду тут навмисно широкий.** В одне поле людина вводить або шість
 * цифр із застосунку, або код відновлення (`XXXX-XXXX`), а розрізняє їх
 * бекенд — він же нормалізує пробіли, дефіси й регістр (`_normalize_code`).
 * Спроба вгадати формат на клієнті («шість цифр — значить TOTP») коштувала б
 * рівно того, заради чого існують коди відновлення: людина, у якої загубився
 * телефон, отримала б «невірний формат» на єдиний код, який у неї лишився.
 *
 * Тому перевіряється тільки те, у чому клієнт справді впевнений: поле не
 * порожнє й не довше за межу схеми бекенда (`MfaCode`, 4–32 символи). Останнє
 * слово — за бекендом.
 */

/** Межі з `MfaCode` у `app/schemas/mfa.py` — щоб форма не слала завідомо відкинуте. */
const MFA_CODE_MIN_LENGTH = 4;
const MFA_CODE_MAX_LENGTH = 32;

const code = z
  .string()
  .trim()
  .min(1, "Введіть код")
  .min(MFA_CODE_MIN_LENGTH, "Код закороткий")
  .max(MFA_CODE_MAX_LENGTH, "Код задовгий");

/** Другий крок входу й підтвердження підключення — те саме поле. */
export const mfaCodeSchema = z.object({ code });

export type MfaCodeInput = z.input<typeof mfaCodeSchema>;
export type MfaCodeValues = z.output<typeof mfaCodeSchema>;

/**
 * Вимкнення 2FA — поточний пароль, як у зміні пароля й видаленні акаунта.
 *
 * Пароль не міряється з тієї ж причини, що на вході: вимоги могли змінитися з
 * часу реєстрації, і «пароль закороткий» замість «пароль невірний» тільки
 * заплутає.
 */
export const mfaDisableSchema = z.object({
  currentPassword: z.string().min(1, "Введіть поточний пароль"),
});

export type MfaDisableInput = z.input<typeof mfaDisableSchema>;
export type MfaDisableValues = z.output<typeof mfaDisableSchema>;
