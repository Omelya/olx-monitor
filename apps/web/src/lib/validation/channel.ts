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
