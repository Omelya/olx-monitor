import { ButtonLink } from "@/components/button-link";
import { FILTERS_ROUTE } from "@/lib/routes";

export default function AppNotFound() {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      <h1 className="font-heading text-lg font-medium">Сторінку не знайдено</h1>
      <p className="text-muted-foreground max-w-md text-sm">
        Можливо, фільтр видалено — або посилання веде на чужий. Свої фільтри завжди тут:
      </p>
      <ButtonLink href={FILTERS_ROUTE}>До списку фільтрів</ButtonLink>
    </div>
  );
}
