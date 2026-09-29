import type { LucideIcon } from "lucide-react";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  BellIcon,
  CheckIcon,
  ChevronRightIcon,
  CircleSlashIcon,
  ClockIcon,
  FileSearchIcon,
  ImageOffIcon,
  LayersIcon,
  MailIcon,
  PencilLineIcon,
  PiggyBankIcon,
  RotateCcwIcon,
  SendIcon,
  TrendingDownIcon,
  TrendingUpIcon,
  TriangleAlertIcon,
} from "lucide-react";
import Link from "next/link";

import { FavoriteToggle } from "@/components/listings/favorite-toggle";
import { RelativeTime } from "@/components/relative-time";
import { Badge } from "@/components/ui/badge";
import type {
  ChannelType,
  DeliveryStatus as DeliveryStatusValue,
  NotificationCheapPrice,
  NotificationListingRead,
  NotificationPriceDrop,
  NotificationRead,
  NotificationSourceRef,
  NotificationType,
  NotificationVersion,
} from "@/lib/api/types";
import { formatMoney, plural, priceDirection } from "@/lib/format";
import { mileageChangeText, mileageChangeTone, mileageDirection } from "@/lib/listings/mileage";
import { listingStatusLabel } from "@/lib/listings/status";
import { cheapPriceText } from "@/lib/notifications/cheap-price";
import { eventBadgeText, type EventBadgeTone } from "@/lib/notifications/event-badge";
import { CHANNELS_ROUTE, historyListingRoute, watchAnchor } from "@/lib/routes";
import { formatGracePeriod } from "@/lib/watches/grace";

/**
 * Рядок історії буває у двох виглядах, і різниця між ними рівно одна.
 *
 * У списку це **оголошення**: остання його зміна плюс `events_total` — скільки
 * всього подій за ним стоїть. На сторінці самого оголошення це вже **подія**:
 * там кожен рядок сам по собі, і згортати нема чого. Решта — фото, значки,
 * ціни, доставка — та сама, тож і компонент той самий; відрізняється лише
 * підвал, який у списку веде далі, а на сторінці нікуди не веде.
 */
type HistoryItem = NotificationRead | NotificationListingRead;

/**
 * Один рядок історії: що надіслали, чим це закінчилося і що з тим оголошенням
 * стало потім.
 *
 * Головне тут — два зрізи одного оголошення поруч. Ціна на момент сповіщення
 * показується **закресленою** поряд з поточною, а не в окремому полі: інакше
 * читачу довелося б порівнювати два числа самому.
 *
 * ⚠️ **«Ціна впала» і «Ціна змінилася» — не одне й те саме, і плутати їх не
 * можна.** Перше — тип самої події: ми написали користувачеві, що оголошення
 * подешевшало, і в рядку видно, про яке саме падіння йшлося. Друге — розбіжність
 * двох зрізів, яку помітили ми й нікому не надсилали. Тому в події про падіння
 * ціни «було» береться **з неї самої** (`price_drop`), а не зі зліпка: поки
 * подія стояла в черзі, оголошення могло подешевшати ще раз, і показувати
 * замість надісланого «було» щось інше означало б суперечити власному ж
 * повідомленню в Telegram.
 */
export function NotificationCard({ item }: { item: NotificationListingRead }) {
  return (
    <li className="bg-card rounded-xl border p-3 sm:p-4">
      <EventBody item={item} favorite />
      <Delivery item={item} />
      <MoreEvents item={item} />
    </li>
  );
}

/**
 * Той самий рядок на сторінці одного оголошення — але вже про **подію**.
 *
 * Ні лічильника подій, ні посилання «показати всі»: людина вже тут, і вести її
 * на сторінку, яку вона читає, означало б закільцювати інтерфейс.
 */
export function NotificationEventCard({ item }: { item: NotificationRead }) {
  return (
    <li className="bg-card rounded-xl border p-3 sm:p-4">
      <EventBody item={item} />
      <Delivery item={item} />
    </li>
  );
}

/**
 * Підвал картки: вхід на сторінку оголошення, а коли є що згортати — ще й
 * лічильник решти подій.
 *
 * ⚠️ **Без лічильника згортання виглядало б утратою.** Оголошення, у якому
 * тричі впала ціна, показується одним рядком з останнім падінням; людина, яка
 * не знає, що решта дві події нікуди не поділися, вирішить, що історія
 * неповна, і клікати не піде. Тому лічильник тут не прикраса, а те, що взагалі
 * робить згортання чесним.
 *
 * 🔴 **Але посилання є завжди, і лічильник ним більше не керує.** Доти, доки
 * рядок зникав на `events_total <= 1`, він був пагінацією, що прикидалася
 * входом: сторінка оголошення несе звіт про авто (реєстр МВС, реєстр розшуку
 * Нацполіції, аукціонні лоти), і з події, яка сталася рівно раз, до нього не
 * було як дійти. А подія, яка сталася раз, — найчастіший рядок стрічки.
 * Тому лічильник став **частиною підпису**, а не умовою показу.
 */
function MoreEvents({ item }: { item: NotificationListingRead }) {
  // Рахуємо **решту**, а не всі події: остання вже показана вище, і «ще 3
  // зміни» під нею читається як обіцянка ще трьох рядків — саме стільки їх на
  // сторінці й буде понад цей.
  const rest = item.events_total - 1;

  return (
    <Link
      href={historyListingRoute(item.listing.id)}
      className="text-muted-foreground hover:text-foreground focus-visible:ring-ring mt-3 flex items-center gap-1.5 rounded-lg border border-dashed px-3 py-2 text-xs focus-visible:ring-3 focus-visible:outline-none"
    >
      {rest > 0 ? (
        <LayersIcon aria-hidden className="size-3.5 shrink-0" />
      ) : (
        <FileSearchIcon aria-hidden className="size-3.5 shrink-0" />
      )}
      <span>
        {rest > 0
          ? `ще ${rest} ${plural(rest, "зміна", "зміни", "змін")} — показати всю історію`
          : "Що ми знаємо про це оголошення"}
      </span>
      <ChevronRightIcon aria-hidden className="ml-auto size-3.5 shrink-0" />
    </Link>
  );
}

/**
 * Спільне тіло обох карток: фото, заголовок, значки, ціни, зміни в тексті.
 *
 * ⚠️ **Заголовок і опис беруться з версії події, а не з `listing`.** Це те, чим
 * розділ був зламаний: `listing` — сьогоднішній стан оголошення, однаковий у
 * всіх рядків, тож історія з трьох подій показувала останню назву тричі. Тепер
 * рядок показує `version` — зріз на момент саме цієї події, — а `previous` дає
 * другий кінець зміни, тобто те, що було до неї.
 *
 * Версії може не бути (`version === null`): рядок оголошення міг з'явитися в
 * базі не через `ListingStore`, і зліпків у нього немає. Тоді лишається
 * поведінка, яка була, — заголовок із `listing`: вигадувати версію з поточного
 * стану означало б підписати сьогоднішні дані вчорашньою датою.
 */
function EventBody({ item, favorite = false }: { item: HistoryItem; favorite?: boolean }) {
  const { listing } = item;
  const version = item.version ?? null;
  const previous = item.previous ?? null;
  const drop = item.price_drop ?? null;
  const cheap = item.cheap_price ?? null;
  const title = version?.title ?? listing.title;
  const priceNow = formatMoney(listing.price, listing.currency);
  const priceThen = formatMoney(item.price_at_notification, item.currency_at_notification);
  const direction = priceDirection(
    item.price_at_notification,
    listing.price,
    item.currency_at_notification,
    listing.currency,
  );

  return (
    <div className="flex gap-3">
      <Thumbnail url={listing.photo_url} title={title} />

      {/*
        Текст розкладається на всю висоту фото — так само, як у картці стрічки
        (`components/filters/listing-card.tsx`). Мініатюра тут та сама, 144 px,
        і на коротких рядках (заголовок в один рядок, без зміни ціни) під
        текстом лишалася б порожня смуга праворуч від фото.
      */}
      <div className="flex min-w-0 flex-1 flex-col justify-center gap-2">
        <div className="space-y-0.5">
          {/*
            Стара назва — над новою й закресленою, як «було» в ціні поруч.
            Тільки коли її справді змінили саме в цій події: інакше це та сама
            назва двічі, тобто чистий шум.
          */}
          {item.title_changed && previous?.title ? (
            <p className="text-muted-foreground text-xs leading-snug line-through">
              {previous.title}
            </p>
          ) : null}
          <div className="flex items-start gap-2">
            <h3 className="min-w-0 flex-1 leading-snug font-medium">
              <a
                href={listing.url}
                target="_blank"
                rel="noreferrer noopener"
                className="focus-visible:ring-ring line-clamp-2 rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
              >
                {title}
              </a>
            </h3>
            {/*
              🔴 `confirmOnRemove` тут увімкнено, а в стрічці фільтра — ні, і
              це не непослідовність. Зняття позначки видаляє стеження, а разом
              з ним каскадом і **його історію сповіщень** — тобто рівно ті
              рядки, серед яких стоїть ця кнопка. Мовчазне зняття виглядало б
              як скасування, а забрало б сторінку з-під людини.
            */}
            {favorite ? (
              <FavoriteToggle
                listingId={listing.id}
                title={title}
                watchId={listing.watch_id}
                confirmOnRemove
                className="-mt-1 -mr-1"
              />
            ) : null}
          </div>
        </div>

        <ul className="flex flex-wrap gap-1.5">
          <li>
            <EventBadge item={item} />
          </li>
          <li>
            <StatusBadge item={item} />
          </li>
          {/*
            ⚠️ **Значків про зміну два роди, і плутати їх не можна.** «Назву
            змінено» — про **саму подію**: у цей момент оголошення перейменували,
            і стара назва стоїть тут же закресленою. «…відтоді» — про те, що
            сталося з оголошенням **після** цієї події й нікому не надсилалося.

            Доки рядок показував сьогоднішній стан, різниці між ними не було
            видно взагалі — обидва читалися як «щось змінилося». Тепер, коли в
            рядку стоїть версія події, підпис має сказати, до якого з двох
            моментів він належить, інакше «Ціна змінилася» під ціною самої
            події виглядає як суперечність.
          */}
          {item.title_changed ? (
            <li>
              <Badge variant="outline" className="gap-1">
                <PencilLineIcon aria-hidden data-icon="inline-start" />
                Назву змінено
              </Badge>
            </li>
          ) : null}
          {item.price_changed ? (
            <li>
              <Badge variant="outline" className="gap-1">
                {direction === "down" ? (
                  <ArrowDownIcon aria-hidden data-icon="inline-start" />
                ) : direction === "up" ? (
                  <ArrowUpIcon aria-hidden data-icon="inline-start" />
                ) : null}
                Ціна змінилася відтоді
              </Badge>
            </li>
          ) : null}
          {item.description_changed ? (
            <li>
              <Badge variant="outline" className="gap-1">
                <PencilLineIcon aria-hidden data-icon="inline-start" />
                Опис змінено відтоді
              </Badge>
            </li>
          ) : null}
        </ul>

        {drop ? (
          <DropPrice drop={drop} />
        ) : cheap ? (
          // Подія про ринок, а не про час: «було» в неї немає й бути не може,
          // натомість є те, проти чого ціна виявилася низькою.
          <CheapPrice cheap={cheap} />
        ) : item.price_changed_here ? (
          // Ціну змінили саме тут, але окремої події про це не було
          // (`content_change` у стеження міняє й ціну теж). Обидва кінці —
          // з версій: у події немає власного «було», як у `price_drop`.
          <VersionPrice previous={previous} version={version} />
        ) : null}

        <DescriptionChange item={item} previous={previous} version={version} />

        <MileageChange previous={previous} version={version} />

        {/*
            Те саме, що поїхало в усі три канали: без цього рядка «знято»
            читається як «сервіс за ним більше не стежить». Тривалість —
            з відповіді (`removed_grace_period_seconds`), а не з копії
            константи бекенда: рядок історії й врізка на `/watches` мають
            називати одне число (`lib/watches/grace.ts`).
          */}
        {item.removed_grace_period_seconds != null ? (
          <p className="text-muted-foreground text-xs">
            Перевірятимемо ще {formatGracePeriod(item.removed_grace_period_seconds)} — раптом
            оголошення повернеться.
          </p>
        ) : null}

        {/*
          ⚠️ **Ціна тут одна, і це ціна події, а не сьогоднішня.** Блоків, які
          можуть її показати, чотири, і вони взаємовиключні: `DropPrice` — коли
          подія сама про зміну ціни й несе обидва числа; `CheapPrice` — коли
          подія порівнює ціну з ринком і несе власну; `VersionPrice` — коли
          ціну змінили в цій події, але події про це не було; і цей рядок —
          коли ціна в події просто стояла й нікуди не рухалася.

          Поточна ціна показується окремим приглушеним рядком і **лише коли
          вона таки зрушила відтоді**. Раніше вона стояла тут головним числом,
          і рядок про подію тижневої давнини називав сьогоднішню ціну — саме
          через це історія й виглядала однаковою.
        */}
        {drop || cheap || item.price_changed_here ? null : (
          <p className="text-sm font-medium">{priceThen ?? priceNow ?? "Ціну не вказано"}</p>
        )}

        {item.price_changed && (drop ? movedSince(drop, listing) : true) ? (
          <p className="text-muted-foreground text-xs">зараз {priceNow ?? "ціну не вказано"}</p>
        ) : null}
      </div>
    </div>
  );
}

/** Класи бейджа під кожен тон. `Record`, бо тон приходить із чистого модуля. */
const TONE_CLASSES: Record<EventBadgeTone, string> = {
  neutral: "",
  good: "gap-1 border-transparent bg-emerald-600 text-white dark:bg-emerald-500",
  warn: "gap-1 border-transparent bg-amber-600 text-white dark:bg-amber-500",
  bad: "gap-1",
  info: "gap-1 border-transparent bg-sky-600 text-white dark:bg-sky-500",
  outline: "gap-1",
  highlight: "gap-1 border-transparent bg-violet-600 text-white dark:bg-violet-500",
};

/**
 * Значок під кожен тип події. `Record`, а не `switch` — і це головне тут.
 *
 * Іконки лежать окремо від підписів (`lib/notifications/event-badge.ts`) з
 * однієї причини: `lucide-react` не можна затягнути в чистий модуль, який
 * тестує `node --test`. Повнота від цього не страждає — обидва словники
 * ключовані одним і тим самим об'єднанням, тож новий тип події ламає збірку
 * двічі.
 *
 * `null` — тип, якому іконка не потрібна: у «знайдено нове» значок сірий і без
 * іконки навмисно, бо це переважна більшість історії, і підписувати кожен
 * рядок яскраво означало б утопити в шумі ті кілька, які справді інші.
 */
const TYPE_ICONS: Record<NotificationType, LucideIcon | null> = {
  new_listing: null,
  price_drop: TrendingDownIcon,
  cheap_price: PiggyBankIcon,
  price_change: TrendingDownIcon,
  content_change: PencilLineIcon,
  listing_removed: CircleSlashIcon,
  listing_restored: RotateCcwIcon,
};

/**
 * Про що було сповіщення.
 *
 * 🔴 **Тип розбирається `Record`-ом по всьому об'єднанню, і це не стиль, а
 * гейт.** Тут двічі сталася та сама помилка. Спершу чотири типи подій стеження
 * малювалися як «Знайдено нове» — історія брехала про кожну з них, і
 * «оголошення знято» виглядало як знахідка. Полагодили це `switch`-ем із
 * `default`, а над ним стояв коментар, що новий тип тепер «впаде в очі як
 * неописаний».
 *
 * **Не падав.** `default:` повертав валідний гарний бейдж «Знайдено нове», тож
 * восьмий тип не впадав в очі, а рівно навпаки — прикидався новинкою. Саме так
 * тут опинився `cheap_price`. Тому `default`-у більше немає: підписи й іконки
 * лежать у двох `Record<NotificationType, …>`, і пропущений член об'єднання
 * ламає `pnpm typecheck`, а не чекає, поки хтось прочитає докстрінг.
 *
 * Текст бейджів живе в `lib/notifications/event-badge.ts` — там він під
 * тестом, бо `node --test` React не піднімає.
 */
function EventBadge({ item }: { item: HistoryItem }) {
  // Напрямок несе сама подія (`price_drop` у відповіді), а не поточна ціна:
  // поки подія стояла в черзі, оголошення могло змінитися ще раз. Ключ не
  // прочитався — лишається нейтральне «Ціна змінилася», а не вигаданий напрямок.
  const shift = item.type === "price_change" ? (item.price_drop ?? null) : null;
  const rose = shift === null ? null : Number(shift.now) > Number(shift.was);

  const { label, tone } = eventBadgeText(item.type, rose);
  const Icon = rose === true ? TrendingUpIcon : TYPE_ICONS[item.type];

  return (
    <Badge
      variant={tone === "neutral" ? "secondary" : tone === "bad" ? "destructive" : undefined}
      className={TONE_CLASSES[tone] || undefined}
    >
      {Icon === null ? null : <Icon aria-hidden data-icon="inline-start" />}
      {label}
    </Badge>
  );
}

/**
 * «Було → стало» з самої події плюс різниця — рівно те, що поїхало в Telegram.
 *
 * Різницю показуємо готовою, а не рахуємо з двох чисел: бекенд уже порахував її
 * для повідомлення, і другий підрахунок тут рано чи пізно розійшовся б з першим
 * на округленні.
 *
 * ⚠️ Блок обслуговує дві події, і в `price_change` (стеження) бувають випадки,
 * яких у падіння не буває: ціни не було з одного боку або продавець
 * перевиставив її в іншій валюті. Тоді `amount`/`percent` приходять `null` —
 * і різниці немає **навмисно**: віднімати там нема чого, а вигадане число
 * гірше за його відсутність. Валюта «було» береться з `was_currency`, коли
 * вона своя.
 */
function DropPrice({ drop }: { drop: NotificationPriceDrop }) {
  const was = formatMoney(drop.was, drop.was_currency ?? drop.currency);
  const now = formatMoney(drop.now, drop.currency);
  const amount = formatMoney(drop.amount, drop.currency);
  const rose = drop.was !== null && drop.now !== null && Number(drop.now) > Number(drop.was);

  return (
    <p className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <span className="text-muted-foreground text-sm line-through">{was ?? "ціни не було"}</span>
      <span className="text-base font-semibold">{now ?? "ціну прибрано"}</span>
      {amount !== null && drop.percent != null ? (
        <span
          className={
            rose
              ? "text-xs font-medium text-amber-700 dark:text-amber-400"
              : "text-xs font-medium text-emerald-700 dark:text-emerald-400"
          }
        >
          {rose ? "+" : "−"}
          {amount} ({formatPercent(drop.percent)}%)
        </span>
      ) : null}
    </p>
  );
}

/**
 * «На скільки й проти чого» — подробиці події про низьку ціну.
 *
 * Форма навмисно та сама, що в `DropPrice` поруч: ціна великим, різниця
 * кольоровим значком біля неї. Дві події в одній стрічці, показані по-різному,
 * виглядали б із різних продуктів — а різняться вони не виглядом, а змістом:
 * `price_drop` каже про **час** («було дорожче»), `cheap_price` — про **ринок**
 * («дорожче в інших»). Тому замість закресленого «було» тут стоїть речення про
 * типову ціну сегмента.
 *
 * 🔴 **Що тут ніколи не з'явиться** (те саме, що на сторінці оголошення, і з
 * тих самих причин — §7.32): одне число замість двох меж кошика, прочерк
 * замість «і вище» і мовчання про зріз. Увесь текст збирається в
 * `lib/notifications/cheap-price.ts`, щоб бути під юніт-тестом; тут — сама
 * лише розкладка.
 *
 * Смуги-кошика (`components/history/price-benchmark.tsx`) тут немає навмисно:
 * у стрічці історії рядок мусить лишатися рядком, а не розростатися в блок на
 * пів картки. Геометрія й так нічого не додає до двох меж, надрукованих
 * словами.
 */
function CheapPrice({ cheap }: { cheap: NotificationCheapPrice }) {
  const { price, benchmark, discount } = cheapPriceText(cheap);

  return (
    <div className="space-y-0.5">
      <p className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="text-base font-semibold">{price ?? "ціну не вказано"}</span>
        {discount === null ? null : (
          <span className="text-xs font-medium text-emerald-700 dark:text-emerald-400">
            {discount}
          </span>
        )}
      </p>
      {benchmark === null ? null : (
        <p className="text-muted-foreground text-xs leading-relaxed">{benchmark}</p>
      )}
    </div>
  );
}

/**
 * «Було → стало» для ціни, яку змінили саме в цій події.
 *
 * Відрізняється від `DropPrice` тим, звідки беруться числа. Там вони з самої
 * події (`event_key`) — це те, що поїхало в Telegram, і воно має лишитися
 * дослівним. Тут події про ціну не було взагалі: зміну видно лише з двох
 * зліпків, тож і показуємо два зліпки. Різниці у відсотках немає навмисно —
 * бекенд її для цього випадку не рахував, а рахувати тут означало б завести
 * другий підрахунок, який рано чи пізно розійдеться з першим на округленні.
 */
function VersionPrice({
  previous,
  version,
}: {
  previous: NotificationVersion | null;
  version: NotificationVersion | null;
}) {
  const was = formatMoney(previous?.price, previous?.currency);
  const now = formatMoney(version?.price, version?.currency);

  return (
    <p className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <span className="text-muted-foreground text-sm line-through">{was ?? "ціни не було"}</span>
      <span className="text-base font-semibold">{now ?? "ціну прибрано"}</span>
    </p>
  );
}

/**
 * Пробіг до правки й після неї.
 *
 * 🔴 **Падіння підсвічується, але не називається шахрайством.** Заради цього
 * випадку ряд пробігу й існує — скручений одометр видно саме як «було 258 тис.,
 * стало 216 тис.», — але висновок лишається людині: продавець міг виправити
 * друкарську помилку, переплутати милі з кілометрами або вказати пробіг іншого
 * авто зі свого гаража. Показуємо факт і привертаємо до нього увагу; слова
 * «скручено» тут немає й бути не може. Та сама засада, що в панелі «Дані про
 * авто» (задача #1055).
 *
 * ⚠️ **Рядок з'являється лише тоді, коли обидві версії мають число.** `null` з
 * будь-якого боку — це «пробігу тоді не було» (не-авто, нове авто, прибране
 * поле), а не нуль: намалювати з цього «стало 0» означало б звинуватити
 * продавця на підставі відсутніх даних. Зростання теж показуємо — це нормальний
 * плин життя авто, — але приглушено, інакше підсвітка знеціниться саме там, де
 * вона потрібна.
 */
function MileageChange({
  previous,
  version,
}: {
  previous: NotificationVersion | null;
  version: NotificationVersion | null;
}) {
  const was = previous?.mileage_thou;
  const now = version?.mileage_thou;
  // `typeof`, а не `??`: нуль — законне значення пробігу (нове авто), і
  // перевірка «на правдивість» мовчки викинула б саме його.
  if (typeof was !== "number" || typeof now !== "number" || was === now) return null;

  const tone = mileageChangeTone(was, now);
  const Icon = mileageDirection(was, now) === "down" ? TrendingDownIcon : TrendingUpIcon;

  return (
    <p
      className={
        tone === "warning"
          ? "text-warning flex flex-wrap items-baseline gap-x-1.5 text-sm font-medium"
          : "text-muted-foreground flex flex-wrap items-baseline gap-x-1.5 text-sm"
      }
    >
      <Icon aria-hidden data-icon="inline-start" />
      {mileageChangeText(was, now)}
    </p>
  );
}

/**
 * Опис до правки й після неї — те, чого в історії не було зовсім.
 *
 * Раніше про зміну опису повідомляв лише значок «Опис змінено»: людина бачила,
 * що текст правили, і не могла дізнатися **що саме** там було. Тепер обидві
 * версії стоять поруч — стара приглушена й закреслена, нова звичайним текстом.
 *
 * ⚠️ **Обрізаємо, а не показуємо цілком.** Опис на OLX буває на кілька екранів,
 * і два таких тексти в кожному рядку історії перетворили б стрічку на полотно,
 * у якому не видно ні дат, ні решти подій. Три рядки на версію — досить, щоб
 * упізнати правку; повний текст завжди за посиланням на саме оголошення.
 *
 * Опису могло не бути з одного боку — це штатний випадок (продавець додав опис
 * або прибрав його), і підпис тоді чесно каже, що там було порожньо, а не
 * лишає діру в розмітці.
 */
function DescriptionChange({
  item,
  previous,
  version,
}: {
  item: HistoryItem;
  previous: NotificationVersion | null;
  version: NotificationVersion | null;
}) {
  if (!item.description_changed_here) {
    return null;
  }
  const before = previous?.description?.trim() || null;
  const after = version?.description?.trim() || null;
  if (before === null && after === null) {
    return null;
  }

  return (
    <div className="bg-muted/40 space-y-1.5 rounded-lg px-3 py-2 text-xs leading-relaxed">
      <p className="text-muted-foreground/80 line-clamp-3 line-through">
        {before ?? "опису не було"}
      </p>
      <p className="text-foreground line-clamp-3">{after ?? "опис прибрано"}</p>
    </div>
  );
}

/** `5.8` → «5,8», `25.0` → «25»: кома українська, зайвий нуль зайвий. */
function formatPercent(value: string | number): string {
  return String(Number(value)).replace(".", ",");
}

/** Чи ціна зрушила після того, як ми написали про зміну. */
function movedSince(drop: NotificationPriceDrop, listing: HistoryItem["listing"]): boolean {
  if (drop.now === null) {
    // Ціну прибрали — «зараз …» тут не додає нічого, крім плутанини.
    return false;
  }
  return Number(listing.price) !== Number(drop.now) || listing.currency !== drop.currency;
}

/**
 * Мініатюра першого фото.
 *
 * Звичайний `<img>`, а не `next/image`: посилання вже приходить з CDN OLX
 * рівно того розміру, який нам потрібен (його підставляє бекенд), тож
 * оптимізатору Next нічого додати — він лише проксіював би чужий CDN через
 * наш сервер і додав ще одну точку відмови.
 */
function Thumbnail({ url, title }: { url: string | null | undefined; title: string }) {
  if (!url) {
    return (
      <div className="bg-muted text-muted-foreground flex size-28 shrink-0 items-center justify-center rounded-lg sm:size-36">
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
      className="bg-muted size-28 shrink-0 rounded-lg object-cover sm:size-36"
    />
  );
}

/**
 * Що з оголошенням зараз.
 *
 * Підпис і колір беруться зі спільного словника (`lib/listings/status.ts`), а
 * не з місцевого `switch`: у стрічці фільтра значок той самий, і два `switch`
 * розійшлися б мовчки — рівно так `archived` і опинився тут підписаним як
 * «Активне».
 */
function StatusBadge({ item }: { item: HistoryItem }) {
  const { label, variant } = listingStatusLabel(item.listing.status);
  return <Badge variant={variant}>{label}</Badge>;
}

/**
 * Підвал картки: коли знайшли, що породило подію і чим закінчилася доставка.
 *
 * ⚠️ Доставок у однієї події стільки, скільки в користувача каналів, і статуси
 * в них розходяться: Telegram міг дійти, а пошта — ні. Тому рядок зверху — це
 * **підсумок** («доїхало хоч кудись?»), а подробиці по каналах показуються
 * окремо й лише тоді, коли їх більше за одну або коли щось пішло не так:
 * людині з одним підключеним Telegram зайвий рядок «telegram: надіслано»
 * нічого не додає.
 *
 * ⚠️ `failed` через жоден непідключений канал — це не збій сервісу, а
 * найчастіший стан у того, хто ще не дійшов до `/channels`. Тому він
 * показується підказкою з посиланням, а не червоною помилкою: лякати
 * користувача власною ненастроєною прив'язкою немає за що.
 *
 * ⚠️ Тексту помилки доставки в API більше немає — і тут він теж не потрібен.
 * Це був сирий рядок від чужого сервісу («535 5.7.8 Resend: invalid API
 * key»), який нічого не казав користувачу й називав провайдера. Замість
 * нього — `failure` (машиночитно, як і вимагає README) і шлях до дії:
 * перевірити канал кнопкою на `/channels`. Сирі тексти лишилися в логах
 * бекенда, де ними користуються при розборі інцидентів.
 */
function Delivery({ item }: { item: HistoryItem }) {
  const deliveries = item.deliveries ?? [];
  const detailed = deliveries.filter((delivery) => delivery.channel_type !== null);
  const showDetails = detailed.length > 1 || detailed.some((row) => row.status !== "sent");

  return (
    <div className="mt-3 space-y-2">
      <div className="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        {/* Дата з роком поруч із «3 дні тому» — те саме, що у стрічці фільтра
            (`filters/listing-card.tsx`): словник у цих карток спільний. */}
        <span className="inline-flex min-w-0 items-center gap-1">
          <ClockIcon aria-hidden className="size-3.5 shrink-0" />
          <RelativeTime iso={item.created_at} withAbsolute />
        </span>
        <Source source={item.source} />
        <DeliveryStatus item={item} />
      </div>

      {showDetails ? (
        <ul className="text-muted-foreground space-y-1 text-xs">
          {detailed.map((delivery, index) => (
            <li
              key={delivery.channel_id ?? `${delivery.channel_type}-${index}`}
              className="flex flex-wrap items-center gap-x-2"
            >
              <ChannelIcon type={delivery.channel_type} />
              <span className="font-medium">{CHANNEL_LABELS[delivery.channel_type ?? ""]}</span>
              <span>— {DELIVERY_LABELS[delivery.status]}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {item.failure === "no_channel" ? (
        <p className="bg-muted/60 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
          Оголошення знайшлося, але надіслати його нікуди — жоден канал ще не підключений.{" "}
          <Link href={CHANNELS_ROUTE} className="text-foreground font-medium underline">
            Підключити канал
          </Link>
        </p>
      ) : null}

      {item.failure === "send_failed" ? (
        <p className="bg-destructive/5 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
          Не вдалося доставити оголошення. Перевірте канал на сторінці{" "}
          <Link href={CHANNELS_ROUTE} className="text-foreground font-medium underline">
            «Канали»
          </Link>{" "}
          — кнопка «Перевірити» надішле тестове повідомлення й покаже, що не так.
        </p>
      ) : null}
    </div>
  );
}

/**
 * Звідки прийшло сповіщення: фільтр чи стеження за оголошенням.
 *
 * Для стеження назви фільтра немає взагалі — `source.name` там дорівнює
 * заголовку оголошення, який стоїть у картці вище. Показувати його вдруге
 * підписом «фільтр «…»» означало б і збрехати, і повторитися, тому підпис
 * свій. Розрізняє випадки `source.kind` (машиночитно), а не здогад за текстом:
 * це та сама вимога, що й для `failure`.
 *
 * ⚠️ **Підпис стеження — посилання, підпис фільтра лишається текстом.** Це не
 * непослідовність, а різниця в тому, куди вести. У стеження є рівно одне
 * місце, де з ним щось роблять, — картка в списку `/watches`, і `watchAnchor`
 * прокручує сторінку саме до неї (той самий якір, яким форма створення веде на
 * «відкрити наявне» при `watch_already_exists`). У фільтра таких місць два —
 * форма умови й стрічка знайденого, — і мовчки обрати за людину одне з них
 * означало б вгадувати; поки вибір не зроблено, чесніше не вдавати посилання
 * там, де його немає.
 *
 * `source.id` для цього приїхав з API з самого початку — саме на цей випадок.
 */
function Source({ source }: { source: NotificationSourceRef }) {
  if (source.kind === "watch") {
    return (
      <Link
        href={watchAnchor(source.id)}
        className="focus-visible:ring-ring hover:text-foreground max-w-full min-w-0 truncate rounded-sm underline underline-offset-2 focus-visible:ring-3 focus-visible:outline-none"
      >
        стеження за оголошенням
      </Link>
    );
  }
  return <span className="max-w-full min-w-0 truncate">фільтр «{source.name}»</span>;
}

/** Назви каналів людською мовою. Ключ `""` — канал уже від'єднали. */
const CHANNEL_LABELS: Record<string, string> = {
  telegram: "Telegram",
  email: "Пошта",
  webpush: "Сповіщення в браузері",
  "": "Канал",
};

const DELIVERY_LABELS: Record<DeliveryStatusValue, string> = {
  pending: "у черзі",
  sent: "надіслано",
  failed: "не надіслано",
};

function ChannelIcon({ type }: { type: ChannelType | null | undefined }) {
  const className = "size-3.5 shrink-0";
  if (type === "email") {
    return <MailIcon aria-hidden className={className} />;
  }
  if (type === "webpush") {
    return <BellIcon aria-hidden className={className} />;
  }
  return <SendIcon aria-hidden className={className} />;
}

function DeliveryStatus({ item }: { item: HistoryItem }) {
  if (item.delivery_status === "sent") {
    return (
      <span className="ml-auto inline-flex items-center gap-1">
        <CheckIcon aria-hidden className="size-3.5 shrink-0" />
        надіслано
        {item.sent_at ? (
          <>
            {" "}
            <RelativeTime iso={item.sent_at} />
          </>
        ) : null}
      </span>
    );
  }
  if (item.delivery_status === "pending") {
    return (
      <span className="ml-auto inline-flex items-center gap-1">
        <SendIcon aria-hidden className="size-3.5 shrink-0" />у черзі на відправку
      </span>
    );
  }
  return (
    <span className="ml-auto inline-flex items-center gap-1">
      <TriangleAlertIcon aria-hidden className="size-3.5 shrink-0" />
      не надіслано
    </span>
  );
}
