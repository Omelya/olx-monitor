import { ClockIcon, FileSearchIcon, ImageOffIcon } from "lucide-react";
import Link from "next/link";

import { FavoriteToggle } from "@/components/listings/favorite-toggle";
import { RelativeTime } from "@/components/relative-time";
import { Badge } from "@/components/ui/badge";
import type { FilterListingRead } from "@/lib/api/types";
import { formatMoney } from "@/lib/format";
import { listingStatusLabel } from "@/lib/listings/status";
import { historyListingRoute } from "@/lib/routes";
import { DEFAULT_LIST_VIEW, type ListView } from "@/lib/listings/view";
import { cn } from "@/lib/utils";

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
 *
 * Два вигляди — та сама картка з іншою розкладкою, а не два компоненти:
 * вміст, підписи й порядок у них однакові, різниця рівно в тому, де стоїть
 * фото (збоку чи згори) і наскільки воно велике. Копія заради `flex-col`
 * розійшлася б із оригіналом на першій же правці тексту.
 */
export function ListingCard({
  item,
  view = DEFAULT_LIST_VIEW,
}: {
  item: FilterListingRead;
  view?: ListView;
}) {
  const price = formatMoney(item.price, item.currency);
  const isGrid = view === "grid";

  return (
    <li className={cn("bg-card rounded-xl border", isGrid ? "h-full p-3" : "p-3 sm:p-4")}>
      <div className={cn(isGrid ? "flex h-full flex-col gap-3" : "flex gap-3")}>
        <Thumbnail url={item.photo_url} title={item.title} view={view} />

        {/*
          У списку текст розтягується на всю висоту фото і ділиться на дві
          групи: головне (заголовок, ціна, стан) притиснуте до верху, дати —
          до низу. Мініатюра (144 px) вища за текст, і без цього поділу під
          ним лишалася порожня смуга праворуч від фото.

          Дати внизу тримає `mt-auto`, а не `justify-between` на контейнері:
          так порядок працює однаково і в списку, і в плитці, де фото зверху
          й розтягувати нема чого, тому лишається звичайний потік.
        */}
        <div className={cn("min-w-0 flex-1", isGrid ? "space-y-2" : "flex flex-col gap-2")}>
          {/*
            Позначка «обране» стоїть у рядку заголовка, а не під карткою:
            це дія над самим оголошенням, і місце поруч із назвою читається
            без підпису. `items-start` — щоб заголовок у два рядки не тягнув
            кнопку вниз за собою.
          */}
          <div className="flex items-start gap-2">
            <h3 className="min-w-0 flex-1 leading-snug font-medium">
              <a
                href={item.url}
                target="_blank"
                rel="noreferrer noopener"
                className="focus-visible:ring-ring line-clamp-2 rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
              >
                {item.title}
              </a>
            </h3>
            <FavoriteToggle
              listingId={item.id}
              title={item.title}
              watchId={item.watch_id}
              className="-mt-1 -mr-1"
            />
          </div>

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

          <p
            className={cn(
              "text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs",
              isGrid ? null : "mt-auto",
            )}
          >
            {/*
              `withAbsolute` — щоб поруч із «3 дні тому» стояла й сама дата.
              Саме тут дата — не прикраса: питання «коли це оголошення взагалі
              з'явилось» задають стрічці, а не картці історії, і відповідати на
              нього підказкою `title` не можна — на телефоні її не видно.
            */}
            <span className="inline-flex items-center gap-1">
              <ClockIcon aria-hidden className="size-3.5 shrink-0" />
              знайдено <RelativeTime iso={item.matched_at} withAbsolute />
            </span>
            {item.published_at ? (
              <span className="inline-flex items-center gap-1">
                додано на OLX <RelativeTime iso={item.published_at} withAbsolute />
              </span>
            ) : null}
          </p>

          {/*
            🔴 Єдиний вхід із картки в те, що ми про це оголошення знаємо, —
            і доти, доки його не було, звіт про авто (реєстр МВС, реєстр
            розшуку Нацполіції, аукціонні лоти) не мав із застосунку жодного
            клікабельного шляху: заголовок веде на OLX, а на сторінку
            оголошення пускало лише посилання «ще N змін» у картці історії,
            тобто рівно тоді, коли подій було щонайменше дві. Авто, знайдене
            фільтром, подій не має взагалі.

            Посилання стоїть у кожній картці, а не лише в авто: стрічка не
            знає категорії (її немає у `FilterListingRead`), а сторінка під
            кожен випадок має названу відповідь — для не-авто це
            `not_a_vehicle`. Обіцяти тут «дані про авто» було б брехнею в
            стрічці холодильників, тому підпис нейтральний.
          */}
          <Link
            href={historyListingRoute(item.id)}
            className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex w-fit items-center gap-1 rounded-sm text-xs focus-visible:ring-3 focus-visible:outline-none"
          >
            <FileSearchIcon aria-hidden className="size-3.5 shrink-0" />
            Що ми знаємо про це оголошення
          </Link>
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
function Thumbnail({
  url,
  title,
  view,
}: {
  url: string | null | undefined;
  title: string;
  view: ListView;
}) {
  // У плитці фото — головне, заради чого цей вигляд і обирають: воно займає всю
  // ширину картки. У списку лишається квадратна мініатюра збоку.
  const shape =
    view === "grid"
      ? "aspect-[4/3] w-full shrink-0 rounded-lg"
      : "size-28 shrink-0 rounded-lg sm:size-36";

  if (!url) {
    return (
      <div className={cn("bg-muted text-muted-foreground flex items-center justify-center", shape)}>
        <ImageOffIcon aria-hidden className="size-7" />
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
      className={cn("bg-muted object-cover", shape)}
    />
  );
}
