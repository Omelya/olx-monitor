import { Pool } from "pg";

/**
 * Прямий запис у Postgres — рівно для однієї речі: історії сповіщень.
 *
 * **Чому не через API.** Сповіщення створює воркер, коли фільтр справді
 * знайшов нове оголошення в OLX. Ендпоінта «створити сповіщення» немає й бути
 * не повинно, а чекати на живу видачу OLX у тесті не можна: це і чужий
 * продакшн, і недетермінований результат. Лишається покласти рядки в базу
 * самим.
 *
 * **Чому це не робить тести крихкими.** Тест не читає чужі дані — він створює
 * свої, під свого користувача, і про них же й питає. Розходження з реальною
 * схемою впаде тут гучною помилкою SQL, а не тихо зіпсує перевірку.
 *
 * Одне з'єднання на воркер Playwright: пул створюється лінивo й закривається
 * у фікстурі.
 */

let pool: Pool | undefined;

export function db(): Pool {
  pool ??= new Pool({
    host: process.env.POSTGRES_HOST ?? "postgres",
    port: Number(process.env.POSTGRES_PORT ?? 5432),
    user: process.env.POSTGRES_USER ?? "olx",
    password: process.env.POSTGRES_PASSWORD ?? "olx",
    database: process.env.POSTGRES_DB ?? "olx_monitor",
    max: 2,
  });
  return pool;
}

export async function closeDb(): Promise<void> {
  await pool?.end();
  pool = undefined;
}

/**
 * Проставити `users.email_verified_at` — «людина підтвердила пошту».
 *
 * Без цього гейт (`VerifiedUser` в `app/api/deps.py`) закрив би створення
 * фільтрів і каналів, тобто пролог майже кожного спека («зареєструвався →
 * створив фільтр») почав би падати з `403`. Проходити справжній шлях
 * підтвердження в кожному тесті означало б перевіряти одне й те саме десятки
 * разів; сам шлях — від листа до знятого гейта — перевіряє
 * `tests/account-email.spec.ts`.
 *
 * Прямий UPDATE, а не API: ендпоінта «підтвердити за мене» немає й бути не
 * повинно, а код із листа в тестах читається звідси ж (`verificationToken`).
 */
export async function verifyAccountEmail(email: string): Promise<void> {
  await db().query("UPDATE users SET email_verified_at = now() WHERE email = $1", [
    email.toLowerCase(),
  ]);
}

/**
 * Код підтвердження пошти акаунта — той самий, що поїхав людині в листі.
 *
 * Читати його з бази, а не з Mailpit, — свідомо: тест перевіряє **шлях
 * підтвердження**, а не доставку пошти, і залежність від поштового сервера
 * зробила б його крихким там, де він нічого не доводить.
 */
export async function verificationToken(email: string): Promise<string> {
  const result = await db().query<{ email_verify_token: string | null }>(
    "SELECT email_verify_token FROM users WHERE email = $1",
    [email.toLowerCase()],
  );
  const token = result.rows[0]?.email_verify_token;
  if (!token) {
    throw new Error(`коду підтвердження для ${email} немає — лист не надсилався?`);
  }
  return token;
}

export type ListingStatus = "active" | "removed" | "archived" | "unknown";
export type DeliveryStatus = "pending" | "sent" | "failed";

/**
 * Типи подій — ті самі шість, що в `app/models/enums.py`. Перші два належать
 * фільтрам, решта чотири — стеженням за окремим оголошенням.
 */
export type NotificationType =
  | "new_listing"
  | "price_drop"
  | "price_change"
  | "content_change"
  | "listing_removed"
  | "listing_restored";

/**
 * Текст помилки, який записує сервіс доставки, коли надсилати нікуди.
 *
 * Мусить збігатися з `NO_CHANNEL_ERROR` у `app/services/delivery.py`, бо саме
 * його показує картка історії. А от **причину** UI бере не звідси: вона лежить
 * машиночитно в `notification_deliveries.failure` (див. `seedNotification`).
 */
export const NO_CHANNEL_ERROR = "Немає активного каналу доставки: жоден канал не підключений";

export interface SeedNotification {
  userId: number;
  /**
   * Фільтр, який «знайшов» оголошення. Не задано — подію породжує стеження за
   * оголошенням: у схемі заповнене рівно одне з двох джерел
   * (`CHECK (num_nonnulls(filter_id, watch_id) = 1)`), тож рядок стеження
   * створюється тут же.
   */
  filterId?: number;
  title: string;
  /** Ціна **зараз**. `null` — «ціну не вказано». */
  price?: number | null;
  currency?: string | null;
  description?: string | null;
  status?: ListingStatus;
  /**
   * Категорія оголошення — потрібна вкладкам по типу («Авто», «Квартири»).
   *
   * ⚠️ Кладіть сюди те, що кладе OLX: для авто це **марка** (973 — BMW), а не
   * «Легкові автомобілі» (108). Вкладка «Авто» рахується по гілці таксономії,
   * тож 973 у неї потрапляє, а сіяти 108 означало б перевіряти випадок, якого
   * в живих даних не буває.
   */
  categoryId?: number;
  deliveryStatus?: DeliveryStatus;
  /**
   * Канал, у який «доставляли». Не задано — `NULL`, як і було: справжній канал
   * більшості тестів історії не потрібен.
   *
   * Потрібен там, де перевіряється **стан каналу**, а не історія події:
   * `GET /channels` бере останню доставку саме за `channel_id`, і рядок із
   * `NULL` у цей зріз не потрапляє взагалі.
   */
  channelId?: number;
  /**
   * Чим «доставляли». Не задано — `telegram`, як і було.
   *
   * Разом із `channelId` має задаватися й він: `channel_type` — історичний
   * факт («поїхало у вебхук»), і рядок, який називає вебхук телеграмом, брехав
   * би саме там, де тест дивиться на канал.
   */
  channelType?: "telegram" | "email" | "webpush" | "webhook";
  /** Текст помилки доставки. `no_channel` UI показує окремою підказкою. */
  error?: string | null;
  /**
   * Ціна на момент сповіщення. Якщо задана й відрізняється від поточної,
   * бекенд позначить рядок як «ціна змінилася» — прапорець рахує SQL, а не ми.
   */
  priceAtNotification?: number | null;
  /** Так само для опису: інший текст → «опис змінено». */
  descriptionAtNotification?: string | null;
  /**
   * Заголовок у зліпку, тобто назва оголошення **на момент події**.
   *
   * Не задано — та сама, що й зараз (`title`). Задано — рядок історії покаже
   * саме її, а поточну лишить у `listing`: історія показує версію події, а не
   * сьогоднішній стан.
   */
  titleAtNotification?: string;
  /**
   * Пробіг у зліпку події — у **тисячах кілометрів**, як його тримають обидва
   * джерела («258 тис. км»).
   *
   * ⚠️ `null` і `0` — різні значення й лишаються різними: `null` означає
   * «пробігу в оголошенні немає» (не-авто, нове авто), `0` — «вказано нульовий
   * пробіг». Ряд пробігу на сторінці історії відрізняє їх, тож сідалка теж
   * мусить.
   */
  mileageAtNotification?: number | null;
  /** Зсув назад у часі — щоб керувати порядком у списку й пагінацією. */
  ageSeconds?: number;
  /**
   * Тип події. Не задано — `new_listing` для фільтра й `price_change` для
   * стеження, тобто рівно те, що було до появи решти типів.
   *
   * ⚠️ Разом із `price_change` має сенс задавати й `eventKey`: обидві ціни
   * «було → стало» історія бере саме з нього, а не з оголошення.
   */
  type?: NotificationType;
  /**
   * Ключ події. Для `price_change` це `«було→стало ВАЛЮТА»`
   * (`app/services/watches.py`), для решти — будь-який рядок: він лише
   * розрізняє події між собою.
   */
  eventKey?: string;
  /**
   * Покласти подію на **вже наявне** оголошення (id з попереднього виклику).
   *
   * Без цього кожна подія отримувала своє оголошення — і згорнутий список,
   * де рядок на оголошення, а не на подію, перевірити було б нічим: три
   * події дали б три картки замість однієї з лічильником. Заголовок, ціна
   * й стан у такому виклику ігноруються: оголошення вже створене, і
   * переписувати його з-під другої події означало б підмінити те, що
   * перевіряє тест.
   */
  listingId?: number;
  /**
   * Версія оголошення **до** тієї, про яку подія, — другий, старіший зліпок.
   *
   * Без нього в оголошення рівно одна версія, і показувати як «було» нема
   * чого: історія показує «до → після», а не «після і ще раз після». Задавати
   * варто лише те, що змінилося, — решта дублюється з версії події, і рядок
   * тоді чесно каже, що це поле не чіпали.
   */
  previousVersion?: {
    title?: string;
    description?: string | null;
    price?: number | null;
    /** Пробіг у попередньому зліпку, у тисячах км, — друга точка ряду. */
    mileage?: number | null;
  };
}

/** Скільки оголошень уже засіяно цим процесом — заготовка унікальних `olx_id`. */
let counter = 0;

/**
 * Наступний `olx_id`, якого точно ні в кого немає.
 *
 * Ключ оголошення в схемі — пара `(source, olx_id)`, а всі сідалки нижче
 * пишуть в одне джерело (`source` лишається на `DEFAULT 'olx'`), тож усередині
 * прогону унікальним має бути саме `olx_id`. Тести йдуть паралельно в кількох
 * процесах — тому в основу йде час, номер процесу й лічильник. Одне місце на
 * всі три сідалки: розійтися формулі тут нема як.
 */
function nextOlxId(): number {
  counter += 1;
  return Number(
    `${String(Date.now()).slice(-9)}${String(process.pid % 100).padStart(2, "0")}${String(counter % 100).padStart(2, "0")}`,
  );
}

/** Що вийшло з `seedNotificationRow`: обидва id, бо потрібні бувають обидва. */
export interface SeededNotification {
  notificationId: number;
  /**
   * Оголошення в **нашій** базі — те саме, що в адресі
   * `/history/{listingId}`, і те саме, що передається наступній події
   * параметром `listingId`, коли тест сіє кілька змін одного оголошення.
   */
  listingId: number;
}

/**
 * Створити оголошення (за потреби — зі зліпком), сповіщення про нього та його
 * доставку.
 *
 * @returns id створеного сповіщення.
 */
export async function seedNotification(seed: SeedNotification): Promise<number> {
  return (await seedNotificationRow(seed)).notificationId;
}

/**
 * Те саме, але віддає ще й id оголошення.
 *
 * Потрібен там, де тест або сіє кілька подій одного оголошення (згорнутий
 * рядок списку), або йде на сторінку його історії за прямою адресою. Стара
 * однозначна сигнатура лишилася поруч: більшості тестів id оголошення не
 * потрібен, і переписувати їх усі заради двох нових було б шумом у діфі.
 */
export async function seedNotificationRow(seed: SeedNotification): Promise<SeededNotification> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");

    const olxId = nextOlxId();
    const createdAt = new Date(Date.now() - (seed.ageSeconds ?? 0) * 1000);

    // Друга й наступні події того самого оголошення: рядок у `listings` уже є,
    // і створювати новий означало б розсипати одну картку на кілька.
    let listingId: string;
    if (seed.listingId !== undefined) {
      listingId = String(seed.listingId);
    } else {
      // Типи параметрів, які йдуть у CASE, проставлені явно. Без цього Postgres
      // виводить тип того самого `$8` двічі — з колонки (`timestamptz`) і з гілки
      // `CASE … ELSE NULL`, де підказки немає взагалі, — і відмовляється:
      // «inconsistent types deduced for parameter $8».
      //
      // `archived` і `removed` обидва означають «зникло з OLX», тому
      // `removed_at` проставляється обом; `archived_at` — лише архівному, бо
      // саме від нього рахується строк видалення (`app/services/lifecycle.py`).
      const listing = await client.query<{ id: string }>(
        `INSERT INTO listings (olx_id, url, title, description, price, currency, status,
                               category_id,
                               first_seen_at, last_seen_at, removed_at, archived_at)
         VALUES ($1, $2, $3, $4, $5, $6, $7::listing_status, $9::int,
                 $8::timestamptz, $8::timestamptz,
                 CASE WHEN $7::listing_status IN ('removed', 'archived')
                      THEN $8::timestamptz ELSE NULL END,
                 CASE WHEN $7::listing_status = 'archived'
                      THEN $8::timestamptz ELSE NULL END)
         RETURNING id`,
        [
          olxId,
          `https://www.olx.ua/d/uk/obyavlenie/e2e-${olxId}.html`,
          seed.title,
          seed.description ?? null,
          seed.price ?? null,
          seed.currency ?? null,
          seed.status ?? "active",
          createdAt,
          seed.categoryId ?? null,
        ],
      );
      listingId = listing.rows[0]!.id;
    }

    // Зліпок потрібен лише там, де тест перевіряє «що змінилося»: без нього
    // обидва прапорці лишаються false — і це штатний, а не зіпсований рядок.
    const wantsSnapshot =
      seed.priceAtNotification !== undefined ||
      seed.descriptionAtNotification !== undefined ||
      seed.titleAtNotification !== undefined ||
      seed.mileageAtNotification !== undefined ||
      seed.previousVersion !== undefined;
    if (wantsSnapshot) {
      // Попередня версія лягає ще на хвилину раніше за версію події: сервіс
      // бере «найсвіжіший зліпок строго до того», і дві однакові мітки
      // зробили б порядок між ними випадковим.
      if (seed.previousVersion !== undefined) {
        const previous = seed.previousVersion;
        await client.query(
          `INSERT INTO listing_snapshots (listing_id, captured_at, price, currency, title,
                                          description, status, mileage_thou)
           VALUES ($1, $2, $3, $4, $5, $6, $7::listing_status, $8)`,
          [
            listingId,
            new Date(createdAt.getTime() - 120_000),
            previous.price ?? seed.priceAtNotification ?? seed.price ?? null,
            seed.currency ?? null,
            previous.title ?? seed.titleAtNotification ?? seed.title,
            previous.description !== undefined
              ? previous.description
              : (seed.descriptionAtNotification ?? seed.description ?? null),
            seed.status ?? "active",
            // `!== undefined`, а не `??`: нуль — законний пробіг, і `??`
            // мовчки підмінив би його наступним значенням.
            previous.mileage !== undefined
              ? previous.mileage
              : (seed.mileageAtNotification ?? null),
          ],
        );
      }
      await client.query(
        `INSERT INTO listing_snapshots (listing_id, captured_at, price, currency, title,
                                        description, status, mileage_thou)
         VALUES ($1, $2, $3, $4, $5, $6, $7::listing_status, $8)`,
        [
          listingId,
          // Строго до сповіщення: сервіс бере найсвіжіший зліпок із
          // `captured_at <= notifications.created_at`.
          new Date(createdAt.getTime() - 60_000),
          seed.priceAtNotification ?? seed.price ?? null,
          seed.currency ?? null,
          seed.titleAtNotification ?? seed.title,
          seed.descriptionAtNotification ?? seed.description ?? null,
          seed.status ?? "active",
          seed.mileageAtNotification ?? null,
        ],
      );
    }

    // Джерело події — або фільтр, або стеження, і рівно одне з двох. Рядок
    // стеження створюється прямо тут: сервісу до нього ще немає, а історія
    // вже має вміти показати таку подію.
    let watchId: string | null = null;
    if (seed.filterId === undefined) {
      const watch = await client.query<{ id: string }>(
        `INSERT INTO listing_watches (user_id, listing_id) VALUES ($1, $2) RETURNING id`,
        [seed.userId, listingId],
      );
      watchId = watch.rows[0]!.id;
    }

    const deliveryStatus = seed.deliveryStatus ?? "sent";
    const notification = await client.query<{ id: string }>(
      `INSERT INTO notifications (user_id, filter_id, watch_id, listing_id, type,
                                  event_key, delivery_status, sent_at, error, created_at)
       VALUES ($1, $2, $3, $4, $5::notification_type, $9,
               $6::notification_delivery_status,
               CASE WHEN $6::notification_delivery_status = 'sent'
                    THEN $7::timestamptz ELSE NULL END, $8, $7::timestamptz)
       RETURNING id`,
      [
        seed.userId,
        seed.filterId ?? null,
        watchId,
        listingId,
        seed.type ?? (watchId === null ? "new_listing" : "price_change"),
        deliveryStatus,
        createdAt,
        seed.error ?? null,
        seed.eventKey ?? "",
      ],
    );
    const notificationId = notification.rows[0]!.id;

    // Доставка — окремий рядок, і сіяти саму лише подію вже не можна.
    //
    // Поки `channel_id` і `sent_at` лежали в `notifications`, події вистачало.
    // Після поділу на події й доставки причина невдачі стала машиночитною і
    // переїхала в `notification_deliveries.failure`; текст `notifications.error`
    // лишився рівно текстом. `app/services/notifications.py` згортає причину
    // події з причин її доставок — і подія **без жодної доставки** виходить
    // `send_failed`, тобто рівно як справжній збій. Тому «нікуди не надіслане»
    // без цього рядка виглядало б червоною помилкою замість підказки.
    //
    // `pending` рядка не отримує навмисно: доставки створює розведення по
    // каналах, і саме так подія виглядає в базі до нього.
    if (deliveryStatus !== "pending") {
      // `channel_type IS NULL` — це не «канал невідомий», а окремий стан
      // «надсилати не було куди»: за ним UI і відрізняє «підключіть канал» від
      // «доставка впала». `channel_id` скрізь NULL — справжній канал тестам не
      // потрібен, а історія доставок переживає його від'єднання за задумом.
      const noChannel = deliveryStatus === "failed" && (seed.error ?? null) === NO_CHANNEL_ERROR;
      await client.query(
        `INSERT INTO notification_deliveries (notification_id, channel_id, channel_type, status,
                                              sent_at, error, failure, created_at)
         VALUES ($1, $7, $2::notification_channel_type, $3::notification_delivery_status,
                 CASE WHEN $3::notification_delivery_status = 'sent'
                      THEN $4::timestamptz ELSE NULL END,
                 $5, $6::notification_delivery_failure, $4::timestamptz)`,
        [
          notificationId,
          noChannel ? null : (seed.channelType ?? "telegram"),
          deliveryStatus,
          createdAt,
          seed.error ?? null,
          deliveryStatus === "failed" ? (noChannel ? "no_channel" : "send_failed") : null,
          seed.channelId ?? null,
        ],
      );
    }

    await client.query("COMMIT");
    return { notificationId: Number(notificationId), listingId: Number(listingId) };
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

export interface SeedFilterListing {
  filterId: number;
  title: string;
  /** Ціна оголошення. `null` — «ціну не вказано». */
  price?: number | null;
  currency?: string | null;
  status?: ListingStatus;
  /** Посилання на перше фото. Без нього картка малює заглушку «Без фото». */
  photoUrl?: string | null;
  /**
   * Зсув `matched_at` назад у часі, секунди.
   *
   * Порядок стрічки — `(matched_at DESC, id DESC)`, тож саме цим тест керує
   * тим, що покаже перша сторінка, а що поїде в другу. Однаковий зсув —
   * теж робочий випадок: другим ключем курсора служить `filter_matches.id`.
   */
  ageSeconds?: number;
}

/**
 * Покласти оголошення у стрічку фільтра — рядок у `listings` плюс збіг у
 * `filter_matches`.
 *
 * **Чому прямо в базу.** Стрічку наповнює воркер, коли фільтр справді знайшов
 * оголошення в OLX: ендпоінта «додай мені збіг» немає й бути не повинно, а
 * чекати на живу видачу чужого продакшну в тесті не можна. Це та сама причина
 * й той самий підхід, що й у `seedNotification` вище.
 *
 * Сповіщення тут навмисно **не** створюється: стрічка фільтра показує все, що
 * він знайшов, незалежно від того, чи поїхало про це повідомлення. Перший
 * прохід воркера якраз і пише збіги мовчки (`app/services/polling.py`).
 *
 * @returns id рядка `listings`.
 */
export async function seedFilterListing(seed: SeedFilterListing): Promise<number> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");

    const olxId = nextOlxId();
    const matchedAt = new Date(Date.now() - (seed.ageSeconds ?? 0) * 1000);

    const listing = await client.query<{ id: string }>(
      `INSERT INTO listings (olx_id, url, title, price, currency, status,
                             first_seen_at, last_seen_at, published_at, removed_at)
       VALUES ($1, $2, $3, $4, $5, $6::listing_status, $7::timestamptz, $7::timestamptz,
               $7::timestamptz,
               CASE WHEN $6::listing_status = 'removed' THEN $7::timestamptz ELSE NULL END)
       RETURNING id`,
      [
        olxId,
        `https://www.olx.ua/d/uk/obyavlenie/e2e-${olxId}.html`,
        seed.title,
        seed.price ?? null,
        seed.currency ?? null,
        seed.status ?? "active",
        matchedAt,
      ],
    );
    const listingId = listing.rows[0]!.id;

    if (seed.photoUrl) {
      // `position` = 0: стрічка бере саме перше фото
      // (`LEFT JOIN LATERAL … ORDER BY position LIMIT 1`).
      await client.query(
        "INSERT INTO listing_photos (listing_id, url, position) VALUES ($1, $2, 0)",
        [listingId, seed.photoUrl],
      );
    }

    await client.query(
      "INSERT INTO filter_matches (filter_id, listing_id, matched_at) VALUES ($1, $2, $3)",
      [seed.filterId, listingId, matchedAt],
    );

    await client.query("COMMIT");
    return Number(listingId);
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

export type WatchStatus = "active" | "gone" | "deleted";

export interface SeedWatch {
  userId: number;
  /** Заголовок оголошення — він же те, за чим тест шукає картку в списку. */
  title: string;
  price?: number | null;
  currency?: string | null;
  /** Посилання на перше фото. Без нього картка малює заглушку «Без фото». */
  photoUrl?: string | null;
  /**
   * Стан **стеження**, не оголошення: `active` — стежимо, `gone` — OLX
   * відповів 410 і йде 24-годинна відстрочка, `deleted` — не повернулося.
   * Статус оголошення в `listings` виставляється під нього: `gone` і
   * `deleted` означають, що воно зняте.
   */
  status?: WatchStatus;
  isActive?: boolean;
  checkIntervalSeconds?: number;
  notifyPrice?: boolean;
  notifyContent?: boolean;
  notifyRemoved?: boolean;
  /** Зсув `created_at` назад у часі: список іде найновішими згори. */
  ageSeconds?: number;
}

/**
 * Створити стеження разом з його оголошенням.
 *
 * **Чому не через `POST /watches`.** Ендпоінт створення — єдиний в API, який
 * ходить у чужий сервіс: він розбирає посилання, питає OLX, чи оголошення
 * живе, і лише тоді пише рядок (README, «Створення: єдиний ендпоінт API, який
 * ходить у чужий сервіс»). Прогін тестів не має слати трафік у чужий
 * продакшн — це те саме правило, через яке довідники сіються зі снімків, а
 * історія сповіщень пишеться прямо в Postgres.
 *
 * ⚠️ Стани `gone` і `deleted` через API не отримати **взагалі**: у них рядок
 * переводить прохід воркера, отримавши від OLX 410 і дочекавшись кінця
 * відстрочки. А саме на цих двох станах тримається половина сторінки —
 * врізка «перевіряємо ще 14 днів», відсутність олівця в `deleted`. Тому
 * єдиний спосіб перевірити їх детерміновано — покласти рядок самим.
 *
 * @returns id створеного стеження.
 */
export async function seedWatch(seed: SeedWatch): Promise<number> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");

    const olxId = nextOlxId();
    const createdAt = new Date(Date.now() - (seed.ageSeconds ?? 0) * 1000);
    const status = seed.status ?? "active";
    // Стеження в `gone`/`deleted` — це наслідок 410 від OLX, тож саме
    // оголошення в цих станах зняте. Розсинхронізувати їх означало б засіяти
    // стан, якого прохід перевірки не створює ніколи.
    const listingStatus: ListingStatus = status === "active" ? "active" : "removed";
    const removedAt = status === "active" ? null : createdAt;

    const listing = await client.query<{ id: string }>(
      `INSERT INTO listings (olx_id, url, title, price, currency, status,
                             first_seen_at, last_seen_at, removed_at)
       VALUES ($1, $2, $3, $4, $5, $6::listing_status, $7::timestamptz, $7::timestamptz, $8)
       RETURNING id`,
      [
        olxId,
        `https://www.olx.ua/d/uk/obyavlenie/e2e-${olxId}.html`,
        seed.title,
        seed.price ?? null,
        seed.currency ?? null,
        listingStatus,
        createdAt,
        removedAt,
      ],
    );
    const listingId = listing.rows[0]!.id;

    if (seed.photoUrl) {
      // `position` = 0: картка бере саме перше фото, тим самим
      // `LEFT JOIN LATERAL … ORDER BY position LIMIT 1`, що й стрічка.
      await client.query(
        "INSERT INTO listing_photos (listing_id, url, position) VALUES ($1, $2, 0)",
        [listingId, seed.photoUrl],
      );
    }

    const watch = await client.query<{ id: string }>(
      `INSERT INTO listing_watches (user_id, listing_id, check_interval_seconds,
                                    notify_price, notify_content, notify_removed,
                                    is_active, status, removed_at, created_at, updated_at)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8::watch_status, $9, $10::timestamptz,
               $10::timestamptz)
       RETURNING id`,
      [
        seed.userId,
        listingId,
        seed.checkIntervalSeconds ?? 3600,
        seed.notifyPrice ?? true,
        seed.notifyContent ?? true,
        seed.notifyRemoved ?? true,
        seed.isActive ?? true,
        status,
        removedAt,
        createdAt,
      ],
    );

    await client.query("COMMIT");
    return Number(watch.rows[0]!.id);
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

/**
 * Виставити роль напряму в базі — мінімальна заміна `scripts/grant_role.py`.
 *
 * 🔴 **Через API це зробити неможливо, і саме тому тут UPDATE.** Роль видає
 * `POST /admin/users/{id}/role`, до якого має дійти вже наявний суперадмін із
 * увімкненою 2FA, — тобто щоб завести першого адміністратора, потрібен
 * адміністратор. Те саме коло розриває й сам сервіс: `scripts/grant_role.py`
 * навмисно обходить правила `app/services/roles.py`. Тест робить те саме
 * одним запитом замість запуску скрипта в чужому контейнері.
 *
 * ⚠️ **Журналу від цього не з'являється**, і це правильно: `admin_audit_log`
 * веде дії **адміністраторів**, а тут ролі ще ні в кого немає. Тест, який
 * перевіряє журнал, має спиратися на дії, зроблені через UI, а не на цю
 * підготовку.
 */
export async function grantRole(
  email: string,
  role: "user" | "moderator" | "superadmin",
): Promise<void> {
  const result = await db().query("UPDATE users SET role = $2 WHERE email = $1", [
    email.toLowerCase(),
    role,
  ]);
  if (result.rowCount !== 1) {
    throw new Error(`роль ${role} не виставлено: акаунта ${email} немає`);
  }
}

// ────────────────────── Реєстри авто (панель «Дані про авто») ──────────────────────

/**
 * Атрибути авто так, як їх пише **продавець** — у `listings.raw->'params'`.
 *
 * 🔴 Ключі тут короткі (`vin_number`, `car_brand`, …), без префіксів
 * `filter_enum_`/`filter_float_`: ті належать простору імен фільтрів пошуку, а
 * в тілі оголошення OLX кладе інші. Помилитися неймспейсом легко, і ціна
 * помилки неочевидна — сервіс не впаде, а тихо віддасть `no_vin` на кожному
 * оголошенні, тобто тест перевірятиме зовсім не той стан, що задумано
 * (`app/olx/models.py::VIN_PARAM_KEY`, `app/services/vehicle_report.py`).
 *
 * Об'єм двигуна — **в літрах**, як і в OLX; у реєстрі він у см³, і приведення
 * робить бекенд.
 */
export interface ListingVehicleParams {
  vin?: string;
  brand?: string;
  model?: string;
  /** Рік випуску за оголошенням. Саме тут роблять розбіжність із реєстром. */
  year?: number;
  color?: string;
  body?: string;
  fuel?: string;
  /** Об'єм двигуна **в літрах** (`2.0`), а не в см³. */
  engineLitres?: number;
  /** Пробіг **у тисячах кілометрів** (`258`), а не в кілометрах. */
  mileageThou?: number;
}

/** Одна реєстраційна дія в наборі МВС. */
export interface RegistryActionSeed {
  vin: string;
  /** Дата дії, `YYYY-MM-DD`. */
  registeredOn: string;
  /**
   * Код операції. Довідник `vehicle_oper_codes` наповнює **міграція**, тож
   * сіяти його не треба: 315 — зміна власника, 254 і 440 — технічні, 540 —
   * вибракування.
   */
  operCode: number;
  brand?: string;
  model?: string;
  /** Рік випуску **за реєстром**. */
  makeYear?: number;
  color?: string;
  body?: string;
  fuel?: string;
  /** Об'єм двигуна в **см³**, як у наборі МВС. */
  capacityCm3?: number;
  /** Рік вивантаження, з якого приїхав рядок. За замовчуванням — рік дії. */
  sourceYear?: number;
}

export interface SeedVehicleListing {
  userId: number;
  title: string;
  /**
   * Категорія OLX. За замовчуванням 108 («Легкові автомобілі»).
   *
   * Бекенд дивиться на VIN у **всій гілці** 108 — у самому корені й у 96
   * марках під ним (Kia — 1037, BMW — 973), бо живі оголошення лежать саме в
   * марках (`app/services/vehicle_report.py`, задача #1041). `null` теж
   * проходить: невідома категорія — це «не знаємо», а не «не авто».
   * `not_a_vehicle` дає категорія з **іншої** гілки — запчастини, мото,
   * нерухомість.
   */
  categoryId?: number | null;
  price?: number | null;
  currency?: string | null;
  params?: ListingVehicleParams;
}

/**
 * Оголошення про авто, яке **бачить** цей користувач, — з атрибутами в `raw`.
 *
 * Окрема сідалка, а не прапорець у `seedNotification`: та не торкається ні
 * `raw`, ні `category_id` взагалі, а панель «Дані про авто» живе рівно з них.
 *
 * ⚠️ **Видимість — обов'язкова частина підготовки, а не деталь.**
 * `GET /listings/{id}/vehicle-report` віддає 404 на оголошення, якого людина
 * не бачила (`app/services/listings.py::listing_is_visible`), і сторінка
 * історії тоді теж 404 — тест упав би на «сторінки немає» замість своєї теми.
 * Видимість дає рядок стеження, бо він не потребує ні фільтра, ні збігу.
 *
 * @returns id оголошення — те саме, що в адресі `/history/{listingId}`.
 */
export async function seedVehicleListing(seed: SeedVehicleListing): Promise<number> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");

    const olxId = nextOlxId();
    const params = vehicleParamRows(seed.params ?? {});
    const listing = await client.query<{ id: string }>(
      `INSERT INTO listings (olx_id, url, title, price, currency, category_id, category_type, raw)
       VALUES ($1, $2, $3, $4, $5, $6, 'offer', $7::jsonb)
       RETURNING id`,
      [
        olxId,
        `https://www.olx.ua/d/uk/obyavlenie/e2e-auto-${olxId}.html`,
        seed.title,
        seed.price ?? null,
        seed.currency ?? null,
        seed.categoryId === undefined ? 108 : seed.categoryId,
        JSON.stringify({ params }),
      ],
    );
    const listingId = listing.rows[0]!.id;

    // Стеження — найдешевший спосіб зробити оголошення видимим (див. вище), і
    // воно ж дає джерело для сповіщення: у схемі заповнене рівно одне з
    // `filter_id` / `watch_id`.
    const watch = await client.query<{ id: string }>(
      "INSERT INTO listing_watches (user_id, listing_id) VALUES ($1, $2) RETURNING id",
      [seed.userId, listingId],
    );
    await client.query(
      `INSERT INTO notifications (user_id, watch_id, listing_id, type, event_key,
                                  delivery_status, sent_at, created_at)
       VALUES ($1, $2, $3, 'new_listing', '', 'sent', now(), now())`,
      [seed.userId, watch.rows[0]!.id, listingId],
    );

    await client.query("COMMIT");
    return Number(listingId);
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

/** `params[]` у тому вигляді, у якому їх кладе парсер OLX: `{key, value}`. */
function vehicleParamRows(params: ListingVehicleParams): { key: string; value: unknown }[] {
  const rows: { key: string; value: unknown }[] = [];
  const push = (key: string, value: string | number | undefined) => {
    if (value !== undefined) {
      rows.push({ key, value: String(value) });
    }
  };
  push("vin_number", params.vin);
  push("car_brand", params.brand);
  push("car_model", params.model);
  push("motor_year", params.year);
  push("color", params.color);
  push("car_body", params.body);
  push("fuel_type", params.fuel);
  push("motor_engine_size_litre", params.engineLitres);
  push("motor_mileage_thou", params.mileageThou);
  return rows;
}

/**
 * Ланцюжок реєстраційних дій МВС за VIN.
 *
 * Разом із рядками сіється й **мітка імпорту** (`vehicle_registry_imports`):
 * без неї панель не має чого сказати про свіжість даних, і рядки про джерело
 * зникають — тобто тест мовчки перевіряв би іншу розкладку.
 */
export async function seedVehicleRegistrations(actions: RegistryActionSeed[]): Promise<void> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");
    for (const action of actions) {
      const year = action.sourceYear ?? Number(action.registeredOn.slice(0, 4));
      await client.query(
        `INSERT INTO vehicle_registrations (vin, registered_on, oper_code, brand, model,
                                            make_year, color, body, fuel, capacity, source_year)
         VALUES ($1, $2::date, $3, $4, $5, $6, $7, $8, $9, $10, $11)
         ON CONFLICT ON CONSTRAINT uq_vehicle_registrations_key DO NOTHING`,
        [
          action.vin,
          action.registeredOn,
          action.operCode,
          action.brand ?? null,
          action.model ?? null,
          action.makeYear ?? null,
          action.color ?? null,
          action.body ?? null,
          action.fuel ?? null,
          action.capacityCm3 ?? null,
          year,
        ],
      );
      await client.query(
        `INSERT INTO vehicle_registry_imports (source_year, resource_id, resource_modified_at,
                                               imported_at, is_closed)
         VALUES ($1, $2, now() - interval '14 days', now() - interval '2 days', true)
         ON CONFLICT (source_year) DO NOTHING`,
        [year, `e2e-${year}`],
      );
    }
    await client.query("COMMIT");
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

/**
 * Покласти VIN у реєстр розшуку Нацполіції.
 *
 * Мітку імпорту ставить `markStolenSnapshotImported` — окремо й навмисно
 * (див. її опис).
 */
export async function seedStolenVehicle(seed: {
  vin: string;
  brand?: string;
  model?: string;
  color?: string;
  seizedOn?: string;
  organUnit?: string;
}): Promise<void> {
  await db().query(
    `INSERT INTO stolen_vehicles (vin, seized_on, brand, model, color, organ_unit)
     VALUES ($1, $2::date, $3, $4, $5, $6)`,
    [
      seed.vin,
      seed.seizedOn ?? null,
      seed.brand ?? null,
      seed.model ?? null,
      seed.color ?? null,
      seed.organUnit ?? null,
    ],
  );
}

/**
 * Мітка «знімок реєстру розшуку в нас є» — рядок у `registry_imports`.
 *
 * 🔴 **Без неї вердикт розшуку — `unknown`, а не `not_wanted`**, скільки б
 * рядків не лежало в `stolen_vehicles`. Це навмисна засада бекенда
 * (`app/services/vehicle_report.py::_wanted`): порожня таблиця означає «ми не
 * перевіряли», а не «все гаразд», і вона ж — головна пастка цієї підготовки.
 * Тест про «не в розшуку» **мусить** її кликати, тест про `unknown` — ні.
 *
 * ⚠️ Мітка **спільна на всю базу** (`dataset` — первинний ключ), тобто
 * глобальний стан: тест, який покладається на її відсутність, не можна
 * ганяти паралельно з тим, який її ставить. Тому обидва живуть в одному
 * `describe` із `test.describe.configure({ mode: "serial" })`.
 */
export async function markStolenSnapshotImported(rows = 1): Promise<void> {
  await db().query(
    `INSERT INTO registry_imports (dataset, imported_at, rows, skipped)
     VALUES ('stolen_vehicles', now(), $1, 0)
     ON CONFLICT (dataset) DO UPDATE SET imported_at = EXCLUDED.imported_at`,
    [rows],
  );
}

/** Прибрати мітку знімка розшуку — щоб перевірити саме стан «не знаємо». */
export async function clearStolenSnapshotMark(): Promise<void> {
  await db().query("DELETE FROM registry_imports WHERE dataset = 'stolen_vehicles'");
}

/** VIN, якого точно немає ні в кого: 17 знаків без I, O та Q. */
export function uniqueVin(prefix = "E2E"): string {
  const body = `${Date.now()}${process.pid}${Math.floor(Math.random() * 1e6)}`.replace(
    /[^0-9]/g,
    "",
  );
  return `${prefix}${body}`.slice(0, 17).padEnd(17, "0").toUpperCase();
}
