import { z } from "zod";

/**
 * Валідація форм входу й реєстрації.
 *
 * Межі пароля збігаються з бекендом (`Settings.password_min_length` /
 * `password_max_length`). Дублювання свідоме: без нього форма мовчки
 * відправляла б завідомо невалідні дані й показувала помилку лише після
 * мережевого запиту. Останнє слово все одно за бекендом.
 */

export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 128;

const email = z
  .string()
  .trim()
  .min(1, "Введіть email")
  .pipe(z.email("Схоже на помилку в адресі — перевірте email"))
  .transform((value) => value.toLowerCase());

export const loginSchema = z.object({
  email,
  // На вході пароль не міряємо: вимоги могли змінитися з часу реєстрації,
  // і «пароль закороткий» замість «невірний пароль» тільки заплутає.
  password: z.string().min(1, "Введіть пароль"),
});

export type LoginInput = z.input<typeof loginSchema>;
export type LoginValues = z.output<typeof loginSchema>;

/**
 * Пароль, який людина щойно вигадала, — ті самі межі, що й на реєстрації.
 * Другий набір правил означав би, що при зміні можна поставити пароль, з яким
 * зареєструватися було б не можна (або навпаки).
 */
const newPassword = z
  .string()
  .min(PASSWORD_MIN_LENGTH, `Пароль має бути не коротшим за ${PASSWORD_MIN_LENGTH} символів`)
  .max(PASSWORD_MAX_LENGTH, `Пароль задовгий — максимум ${PASSWORD_MAX_LENGTH} символів`);

export const registerSchema = z
  .object({
    email,
    password: newPassword,
    passwordConfirm: z.string().min(1, "Повторіть пароль"),
  })
  .refine((values) => values.password === values.passwordConfirm, {
    message: "Паролі не збігаються",
    path: ["passwordConfirm"],
  });

export type RegisterInput = z.input<typeof registerSchema>;
export type RegisterValues = z.output<typeof registerSchema>;

/**
 * Зміна пароля на сторінці налаштувань.
 *
 * Поточний пароль тут не міряється — рівно з тієї ж причини, що й на вході:
 * вимоги могли змінитися з часу реєстрації, і «пароль закороткий» замість
 * «поточний пароль невірний» тільки заплутає.
 *
 * Друга перевірка — що новий пароль не збігається зі старим. Бекенд таке
 * приймає (це не помилка й не діра), але мовчки розлогінити всі свої пристрої,
 * не змінивши при цьому пароля, — точно не те, чого людина хотіла.
 */
export const passwordChangeSchema = z
  .object({
    currentPassword: z.string().min(1, "Введіть поточний пароль"),
    newPassword,
    newPasswordConfirm: z.string().min(1, "Повторіть новий пароль"),
  })
  .refine((values) => values.newPassword === values.newPasswordConfirm, {
    message: "Паролі не збігаються",
    path: ["newPasswordConfirm"],
  })
  .refine((values) => values.newPassword !== values.currentPassword, {
    message: "Новий пароль такий самий, як поточний",
    path: ["newPassword"],
  });

export type PasswordChangeInput = z.input<typeof passwordChangeSchema>;
export type PasswordChangeValues = z.output<typeof passwordChangeSchema>;
