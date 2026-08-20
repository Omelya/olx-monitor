import { EyeIcon } from "lucide-react";

/**
 * Порожній список стежень.
 *
 * Як і в фільтрів, тут не «нічого немає», а пояснення, **чим стеження
 * відрізняється від фільтра**: це найчастіше непорозуміння в цій парі
 * розділів. Фільтр приносить те, що з'явилося за запитом; стеження говорить
 * про одне конкретне оголошення, яке людина вже знайшла.
 *
 * Кнопки тут немає навмисно: форма додавання стоїть просто над списком, і
 * дублювати її кнопкою-заглушкою означало б вести людину до того, що вже
 * видно на екрані.
 */
export function WatchesEmptyState() {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      <EyeIcon aria-hidden className="text-muted-foreground size-10" />
      <div className="space-y-1">
        <h2 className="font-heading text-lg font-medium">Поки що жодного стеження</h2>
        <p className="text-muted-foreground mx-auto max-w-md text-sm">
          Стеження — це одне конкретне оголошення, яке ви вже знайшли: ми перевірятимемо його за
          розкладом і напишемо, якщо зміниться ціна чи опис або його знімуть з публікації. Вставте
          посилання у формі вище — і воно з&apos;явиться тут.
        </p>
      </div>
    </div>
  );
}
