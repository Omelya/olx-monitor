import { ConstructionIcon } from "lucide-react";

/**
 * Заглушка розділу адмінки, який ще не збудований.
 *
 * ⚠️ **Заглушки з'явилися разом із навігацією навмисно.** Смуга розділів
 * показує всі чотири пункти з першого дня — так видно карту адмінки цілком, —
 * а посилання, що веде в 404, читається як поломка сервісу, а не як «ще не
 * зробили». Різниця важлива саме тут: цей екран відкривають, коли щось уже
 * зламалося, і зайвий сигнал «і це теж не працює» коштує дорого.
 *
 * Кожна заглушка чесно каже, **що саме** тут буде: бекенд усіх трьох розділів
 * уже готовий і змерджений, лишився інтерфейс.
 */
export function SectionPlaceholder({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-start gap-3 rounded-xl border border-dashed px-6 py-12">
      <div className="flex items-center gap-2">
        <ConstructionIcon aria-hidden className="text-muted-foreground size-5 shrink-0" />
        <h1 className="font-heading text-lg font-medium">{title}</h1>
      </div>
      <p className="text-muted-foreground max-w-xl text-sm leading-relaxed">{children}</p>
      <p className="text-muted-foreground text-xs">
        Розділ з&apos;явиться в одній із наступних задач.
      </p>
    </div>
  );
}
