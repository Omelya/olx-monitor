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

export type ListingStatus = "active" | "removed" | "unknown";
export type DeliveryStatus = "pending" | "sent" | "failed";

/**
 * Текст, який бекенд перетворює на машиночитне `failure: "no_channel"`.
 *
 * Мусить збігатися з `NO_CHANNEL_ERROR` у `app/services/delivery.py` — саме за
 * ним `app/services/notifications.py` відрізняє «Telegram не підключений» від
 * справжнього збою доставки. Розбіжність зламає рівно один тест, і той скаже,
 * що саме розійшлося.
 */
export const NO_CHANNEL_ERROR = "Немає активного каналу доставки: Telegram не підключений";

export interface SeedNotification {
  userId: number;
  filterId: number;
  title: string;
  /** Ціна **зараз**. `null` — «ціну не вказано». */
  price?: number | null;
  currency?: string | null;
  description?: string | null;
  status?: ListingStatus;
  deliveryStatus?: DeliveryStatus;
  /** Текст помилки доставки. `no_channel` UI показує окремою підказкою. */
  error?: string | null;
  /**
   * Ціна на момент сповіщення. Якщо задана й відрізняється від поточної,
   * бекенд позначить рядок як «ціна змінилася» — прапорець рахує SQL, а не ми.
   */
  priceAtNotification?: number | null;
  /** Так само для опису: інший текст → «опис змінено». */
  descriptionAtNotification?: string | null;
  /** Зсув назад у часі — щоб керувати порядком у списку й пагінацією. */
  ageSeconds?: number;
}

/** Скільки сповіщень уже засіяно цим процесом — заготовка унікальних `olx_id`. */
let counter = 0;

/**
 * Створити оголошення (за потреби — зі зліпком) і сповіщення про нього.
 *
 * @returns id створеного сповіщення.
 */
export async function seedNotification(seed: SeedNotification): Promise<number> {
  const client = await db().connect();
  try {
    await client.query("BEGIN");

    // `olx_id` унікальний у схемі, а тести йдуть паралельно в кількох
    // процесах — тому в основу йде час, номер процесу й лічильник.
    counter += 1;
    const olxId = Number(
      `${String(Date.now()).slice(-9)}${String(process.pid % 100).padStart(2, "0")}${String(counter % 100).padStart(2, "0")}`,
    );
    const createdAt = new Date(Date.now() - (seed.ageSeconds ?? 0) * 1000);

    // Типи параметрів, які йдуть у CASE, проставлені явно. Без цього Postgres
    // виводить тип того самого `$8` двічі — з колонки (`timestamptz`) і з гілки
    // `CASE … ELSE NULL`, де підказки немає взагалі, — і відмовляється:
    // «inconsistent types deduced for parameter $8».
    const listing = await client.query<{ id: string }>(
      `INSERT INTO listings (olx_id, url, title, description, price, currency, status,
                             first_seen_at, last_seen_at, removed_at)
       VALUES ($1, $2, $3, $4, $5, $6, $7::listing_status, $8::timestamptz, $8::timestamptz,
               CASE WHEN $7::listing_status = 'removed' THEN $8::timestamptz ELSE NULL END)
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
      ],
    );
    const listingId = listing.rows[0]!.id;

    // Зліпок потрібен лише там, де тест перевіряє «що змінилося»: без нього
    // обидва прапорці лишаються false — і це штатний, а не зіпсований рядок.
    const wantsSnapshot =
      seed.priceAtNotification !== undefined || seed.descriptionAtNotification !== undefined;
    if (wantsSnapshot) {
      await client.query(
        `INSERT INTO listing_snapshots (listing_id, captured_at, price, currency, title,
                                        description, status)
         VALUES ($1, $2, $3, $4, $5, $6, $7::listing_status)`,
        [
          listingId,
          // Строго до сповіщення: сервіс бере найсвіжіший зліпок із
          // `captured_at <= notifications.created_at`.
          new Date(createdAt.getTime() - 60_000),
          seed.priceAtNotification ?? seed.price ?? null,
          seed.currency ?? null,
          seed.title,
          seed.descriptionAtNotification ?? seed.description ?? null,
          seed.status ?? "active",
        ],
      );
    }

    const deliveryStatus = seed.deliveryStatus ?? "sent";
    const notification = await client.query<{ id: string }>(
      `INSERT INTO notifications (user_id, filter_id, listing_id, delivery_status, sent_at,
                                  error, created_at)
       VALUES ($1, $2, $3, $4::notification_delivery_status,
               CASE WHEN $4::notification_delivery_status = 'sent'
                    THEN $5::timestamptz ELSE NULL END, $6, $5::timestamptz)
       RETURNING id`,
      [seed.userId, seed.filterId, listingId, deliveryStatus, createdAt, seed.error ?? null],
    );

    await client.query("COMMIT");
    return Number(notification.rows[0]!.id);
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}
