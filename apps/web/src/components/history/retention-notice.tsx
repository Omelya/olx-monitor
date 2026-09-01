import { ArchiveIcon } from "lucide-react";

import { RETENTION_STEPS, RETENTION_SUMMARY } from "@/lib/notifications/retention";

/**
 * Врізка про строк зберігання — те, чого людина не дізнається інакше.
 *
 * ## Навіщо вона взагалі
 *
 * Сторінка обіцяє «всю історію оголошення», і без цього абзацу обіцянка
 * читалася б як «назавжди». Насправді історія скінченна: оголошення, зняте
 * з OLX, спершу йде в архів, а потім видаляється разом зі своїми цінами,
 * збігами й сповіщеннями. Людина, яка розраховувала повернутися сюди через
 * півроку, має дізнатися про це **зараз**, а не тоді, коли рядка вже немає.
 *
 * ## Чому не попередження
 *
 * Це пояснення, а не помилка: скінченний строк — свідоме рішення, бо
 * безстрокове зберігання чужих персональних даних було б гіршою обіцянкою.
 * Тому врізка нейтральна — жодного червоного, жодної «уваги»: `muted`,
 * пунктирна рамка й спокійний тон.
 *
 * ## Звідки текст
 *
 * З `lib/notifications/retention.ts`, а не звідси: числа й формулювання вже
 * узгоджені в `README` («Життєвий цикл оголошення») і `docs/promises.md` 1.6,
 * і третьої редакції того самого речення бути не повинно. Тут лишається сама
 * розкладка.
 */
export function RetentionNotice() {
  return (
    <section
      aria-labelledby="retention-notice-heading"
      className="text-muted-foreground rounded-xl border border-dashed px-4 py-3 text-sm"
    >
      <h2
        id="retention-notice-heading"
        className="text-foreground flex items-center gap-2 font-medium"
      >
        <ArchiveIcon aria-hidden className="size-4 shrink-0" />
        Скільки зберігається ця історія
      </h2>
      <p className="mt-2 leading-relaxed">{RETENTION_SUMMARY}</p>
      <ul className="mt-2 space-y-1 leading-relaxed">
        {RETENTION_STEPS.map((step) => (
          <li key={step} className="flex gap-2">
            <span aria-hidden className="text-muted-foreground/60 select-none">
              —
            </span>
            <span>{step}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
