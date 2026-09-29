import { ArrowLeftIcon } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ApiErrorState } from "@/components/api-error-state";
import { MileageSeries } from "@/components/history/mileage-series";
import { NotificationEventCard } from "@/components/history/notification-card";
import { PriceBenchmark } from "@/components/history/price-benchmark";
import { RetentionNotice } from "@/components/history/retention-notice";
import { VehicleReport } from "@/components/history/vehicle-report";
import { Badge } from "@/components/ui/badge";
import { pageTitle } from "@/lib/brand";
import { formatDate, formatMoney, plural } from "@/lib/format";
import { readListingPriceBenchmark, readListingVehicleReport } from "@/lib/listings/data";
import { listingStatusLabel } from "@/lib/listings/status";
import { listListingNotifications } from "@/lib/notifications/data";
import { HISTORY_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: pageTitle("Історія оголошення") };

// Історія залежить від користувача й від стану оголошення на OLX — кешувати нема чого.
export const dynamic = "force-dynamic";

/**
 * Повна історія одного оголошення — усе, що з ним відбувалося, найновіше згори.
 *
 * Це розгортання рядка зі списку: там видно останню зміну й лічильник «ще N»,
 * тут — кожна подія окремим рядком. Фільтрів немає навмисно (людина прийшла
 * подивитися **все**), пагінації теж: `EVENTS_PAGE_SIZE` узятий так, щоб
 * реальна історія оголошення вміщалася на одну сторінку, а гортати щойно
 * розгорнуте було б кроком назад. Якщо подій усе-таки більше, сторінка про це
 * чесно каже замість того, щоб мовчки обрізати список.
 *
 * ⚠️ **Врізка про строк зберігання — обов'язкова частина сторінки, а не
 * прикраса.** Обіцяючи «всю історію», сторінка мусить сказати й те, що історія
 * скінченна: інакше людина дізнається про строк тоді, коли рядка вже немає.
 *
 * 🔴 **Чуже або неіснуюче оголошення — 404, а не порожня сторінка.** Так його
 * віддає й бекенд, і однаково для обох випадків: інакше перебором id можна
 * було б з'ясувати, що в чужій історії щось є. Порожня сторінка тут теж не
 * підійшла б — вона читалася б як «подій поки немає», хоч насправді цього
 * оголошення в історії немає й не буде.
 */
export default async function ListingHistoryPage({
  params,
}: {
  params: Promise<{ listingId: string }>;
}) {
  const { listingId } = await params;
  const id = Number(listingId);
  if (!Number.isSafeInteger(id) || id < 1) {
    notFound();
  }

  // Бенчмарк і звіт про авто їдуть у тому ж `Promise.all`, що й історія: це
  // три незалежні читання однієї сторінки, і послідовно вони лише додали б їй
  // затримки.
  const [page, benchmark, vehicle] = await Promise.all([
    listListingNotifications(id),
    readListingPriceBenchmark(id),
    readListingVehicleReport(id),
  ]);
  if (!page.ok) {
    if (page.failure.status === 404) {
      notFound();
    }
    return <ApiErrorState failure={page.failure} title="Не вдалося завантажити історію" />;
  }

  const { items, total, has_more: hasMore } = page.data;
  // 🔴 Нуль подій — штатний стан, а не помилка. Оголошення, яке знайшов
  // фільтр, події не має доти, доки з ним щось не сталося: перший прохід
  // воркера пише збіги мовчки. Саме такі оголошення й приходять сюди по звіт
  // про авто, тож 404 на них закривав фічу рівно для її головного випадку.
  // Заголовок тоді малюється з `page.data.listing` — його бекенд кладе саме
  // на цей випадок; `null` тут лишається тільки як 404.
  const listing = items[0]?.listing ?? page.data.listing;
  if (!listing) {
    notFound();
  }
  const status = listingStatusLabel(listing.status);
  const price = formatMoney(listing.price, listing.currency);

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <Link
          href={HISTORY_ROUTE}
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm text-sm focus-visible:ring-3 focus-visible:outline-none"
        >
          <ArrowLeftIcon aria-hidden className="size-4" />
          До історії
        </Link>

        <h1 className="font-heading text-2xl font-semibold tracking-tight break-words">
          {/*
            Заголовок веде на OLX — так само, як у рядку списку. Сама сторінка
            вмісту оголошення не показує й показувати не буде: ми журнал змін,
            а не дзеркало OLX.
          */}
          <a
            href={listing.url}
            target="_blank"
            rel="noreferrer noopener"
            className="focus-visible:ring-ring rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
          >
            {listing.title}
          </a>
        </h1>

        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <Badge variant={status.variant}>{status.label}</Badge>
          <span className="text-sm font-medium">{price ?? "Ціну не вказано"}</span>
        </div>

        {/*
          Бенчмарк — доповнення до ціни, а не сама сторінка. Якщо він не
          приїхав, історія все одно має відкритися, тому помилка тут ковтається
          мовчки: «Порівняти нема з чим» від сервісу — це відповідь, а збій
          мережі — ні, і видавати одне за одне не можна.
        */}
        {benchmark.ok ? <PriceBenchmark benchmark={benchmark.data} /> : null}

        {/*
          🔴 Панель авто не зникає на «даних немає» — `no_vin`, `invalid_vin` і
          `not_found` це названі відповіді сервісу про авто-оголошення, і
          мовчазне зникнення читалося б як «із авто все гаразд». Тут вона
          зникає лише на **збої запиту**: це вже не відповідь, і видавати одне
          за одне не можна — так само, як із бенчмарком вище.

          ⚠️ Із задачі #974 «не зникає» означає «лишається названою
          відповіддю», а не «лишається такою самою заввишки»: там, де реєстр не
          відповів, панель згортається до одного рядка, а врізки, яким нема чого
          сказати, зникають усередині неї.

          ⚠️ Із задачі #1055 є один стан, у якому панелі немає **зовсім** —
          `not_a_vehicle`: під оголошенням про квартиру звірка з реєстром
          транспортних засобів нікого не обманює, бо питання не стоїть. Умови
          цієї в JSX немає навмисно — вона в `shouldRenderPanel`
          (`lib/listings/vehicle-report.ts`), під юніт-тестом, поряд із
          `shouldShowFullPanel`, і компонент сам віддає `null`. Тут лишається та
          сама єдина умова: відповідь малюємо, збій — ні.
        */}
        {vehicle.ok ? <VehicleReport report={vehicle.data} /> : null}

        {/*
          Ряд пробігу збирається з тих самих зліпків, що вже приїхали в подіях,
          — жодного додаткового запиту тут немає й не треба.

          ⚠️ Беремо **обидва** кінці кожної події (`version` і `previous`):
          `previous` найстарішої події — це версія, якої немає в жодному
          `version`, і без неї ряд мовчки втрачав би найпершу точку, тобто те
          саме «з чого починали». Дублікати й прогалини прибирає
          `buildMileageSeries`.

          Умови «чи показувати» тут немає навмисно — вона в
          `shouldRenderMileage`, і компонент сам віддає `null` там, де пробігу
          немає (квартири, телефони — переважна більшість категорій).
        */}
        <MileageSeries
          versions={items.flatMap((item) => [item.previous, item.version])}
          formatDate={(iso) => formatDate(iso)}
        />

        {/*
          «0 подій — найновіші згори» читалося б як збій. Порожня історія — це
          named-відповідь: оголошення знайшов фільтр, а сповіщень про нього ще
          не було. Панелі вище при цьому повні, і саме заради них сюди й
          прийшли.
        */}
        <p className="text-muted-foreground text-sm">
          {total === 0
            ? "Сповіщень про це оголошення ще не було — його знайшов фільтр."
            : `${total} ${plural(total, "подія", "події", "подій")} — найновіші згори.`}
        </p>
      </div>

      <ul className="space-y-3">
        {items.map((item) => (
          <NotificationEventCard key={item.id} item={item} />
        ))}
      </ul>

      {hasMore ? (
        <p className="text-muted-foreground text-sm">
          Показано перші {items.length} подій із {total}.
        </p>
      ) : null}

      <RetentionNotice />
    </div>
  );
}
