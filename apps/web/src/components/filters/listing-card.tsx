import { ClockIcon, ImageOffIcon } from "lucide-react";

import { RelativeTime } from "@/components/relative-time";
import { Badge } from "@/components/ui/badge";
import type { FilterListingRead } from "@/lib/api/types";
import { formatMoney } from "@/lib/format";
import { listingStatusLabel } from "@/lib/listings/status";

/**
 * Одне оголошення у стрічці фільтра: фото, заголовок, ціна, стан і коли його
 * знайшли.
 *
 * Мова позначок і розкладка навмисно ті самі, що в картці історії
 * (`components/history/notification-card.tsx`): це та сама сутність у двох
 * списках, і два різні діалекти для «знято з продажу» зробили б із них два
 * різні застосунки. Спільного компонента з історії при цьому не вийшло б —
 * там картка про **подію** (що надіслали, чим це скінчилося, як змінилася
 * ціна), тут про **оголошення**; спільним лишається словник, а не структура.
 */
export function ListingCard({ item }: { item: FilterListingRead }) {
  const price = formatMoney(item.price, item.currency);

  return (
    <li className="bg-card rounded-xl border p-3 sm:p-4">
      <div className="flex gap-3">
        <Thumbnail url={item.photo_url} title={item.title} />

        <div className="min-w-0 flex-1 space-y-2">
          <h3 className="leading-snug font-medium">
            <a
              href={item.url}
              target="_blank"
              rel="noreferrer noopener"
              className="focus-visible:ring-ring line-clamp-2 rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
            >
              {item.title}
            </a>
          </h3>

          <p className="text-sm font-medium">{price ?? "Ціну не вказано"}</p>

          {/*
            Позначка тільки тоді, коли оголошення вже не активне. «Активне» —
            переважна більшість стрічки, і підписувати кожен рядок означало б
            утопити в шумі ті кілька, які справді інші (те саме міркування, що
            й для «знайдено нове» в історії).
          */}
          {item.status === "active" ? null : (
            <ul className="flex flex-wrap gap-1.5">
              <li>
                <StatusBadge status={item.status} />
              </li>
            </ul>
          )}

          <p className="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <span className="inline-flex items-center gap-1">
              <ClockIcon aria-hidden className="size-3.5 shrink-0" />
              знайдено <RelativeTime iso={item.matched_at} />
            </span>
            {item.published_at ? (
              <span className="inline-flex items-center gap-1">
                додано на OLX <RelativeTime iso={item.published_at} />
              </span>
            ) : null}
          </p>
        </div>
      </div>
    </li>
  );
}

/**
 * Що з оголошенням зараз. Те саме, що в картці історії, — і словами тими
 * самими, бо словник у них тепер спільний (`lib/listings/status.ts`).
 *
 * Доки тут стояв власний `if`, «те саме» трималося на домовленості — і
 * зламалося на `archived`: новий стан падав у `else` й читався як «стан
 * невідомий», хоч про архівне оголошення відомо все, крім імені продавця.
 */
function StatusBadge({ status }: { status: FilterListingRead["status"] }) {
  const { label, variant } = listingStatusLabel(status);
  return <Badge variant={variant}>{label}</Badge>;
}

/**
 * Мініатюра першого фото.
 *
 * Звичайний `<img>`, а не `next/image`: посилання вже приходить з CDN OLX
 * рівно того розміру, який нам потрібен (`;s=400x400` підставляє бекенд), тож
 * оптимізатору Next нічого додати — він лише проксіював би чужий CDN через наш
 * сервер і додав ще одну точку відмови.
 */
function Thumbnail({ url, title }: { url: string | null | undefined; title: string }) {
  if (!url) {
    return (
      <div className="bg-muted text-muted-foreground flex size-20 shrink-0 items-center justify-center rounded-lg sm:size-24">
        <ImageOffIcon aria-hidden className="size-5" />
        <span className="sr-only">Без фото</span>
      </div>
    );
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element -- див. докстрінг вище
    <img
      src={url}
      alt={title}
      loading="lazy"
      decoding="async"
      className="bg-muted size-20 shrink-0 rounded-lg object-cover sm:size-24"
    />
  );
}
