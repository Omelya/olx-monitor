# OLX Monitor

Каркас монорепо: FastAPI + Celery + PostgreSQL + Redis + Next.js, який піднімається
однією командою через Docker Compose. Бізнес-логіки поки немає — це фундамент, на
який наступні задачі кладуть код.

## Стек

| Шар          | Технології                                                          |
| ------------ | ------------------------------------------------------------------- |
| Backend      | Python 3.12, FastAPI, Uvicorn, пакети через [`uv`](https://docs.astral.sh/uv/) |
| Черги        | Celery 5 + Redis (брокер і result backend), Celery Beat              |
| БД           | PostgreSQL 16, SQLAlchemy 2.0 (async, `asyncpg`), Alembic            |
| Frontend     | Next.js 15 (App Router), TypeScript, Tailwind v4, shadcn/ui, pnpm    |
| Інфраструктура | Docker Compose                                                    |

## Структура

```
apps/
  api/            # FastAPI + Celery worker + beat + Telegram-бот (один пакет)
    app/
      main.py     # FastAPI-застосунок, CORS, lifespan, метадані OpenAPI
      worker.py   # інстанс Celery (entrypoint для worker і beat)
      bot.py      # entrypoint Telegram-бота (long polling)
      api/
        deps.py   # спільні залежності, зокрема get_current_user
        routes/   # ендпоінти: health, auth, users, filters, channels, notifications
      core/       # config, db, redis, logging, security, errors, token_store,
                  # locks (координація воркерів), loop (event loop воркера)
      models/     # SQLAlchemy-моделі (див. docs/schema.md)
      olx/        # клієнт до API OLX: client, params, models, tls, text
      telegram/   # межа з aiogram: transport, sender (ретраї, 429, темп),
                  # messages (формат і екранування), handlers (/start), identity
      schemas/    # Pydantic: контракт HTTP-шару
      services/   # бізнес-логіка, окремо від маршрутів: auth, filters,
                  # polling, listings, tracking, channels, telegram_link,
                  # delivery, notifications
      tasks/      # Celery-задачі: polling, delivery, tracking
    alembic/      # міграції
    tests/        # pytest + httpx.AsyncClient проти справжньої БД
      olx/        # офлайн-тести клієнта проти зразків docs/olx-api/samples
  web/            # Next.js 15 (App Router) — див. apps/web/README.md
    src/
      app/        # (auth): /login, /register · (app): /filters*, /channels, /history
                  # api/auth: Route Handler-и
      components/ # ui/ (shadcn), form/, auth/, filters/, channels/, history/
      lib/
        api/      # schema.d.ts (згенерований з /openapi.json) + клієнт + помилки
        auth/     # httpOnly-куки, сесія, оновлення токена
        filters/  # Server Actions і читання фільтрів
        channels/ # Server Actions і читання каналів сповіщень
        notifications/ # читання історії сповіщень і розбір її URL-параметрів
      middleware.ts  # редіректи за станом сесії + оновлення access-токена
docs/
  schema.md       # опис схеми БД: сутності, зв'язки, індекси, каскади
docker/           # Dockerfile.api, Dockerfile.web
docker-compose.yml           # базовий стек (prod-подібний)
docker-compose.override.yml  # dev: hot reload + проброс портів postgres/redis
Makefile
```

## Вимоги

- Docker ≥ 24 з плагіном Compose v2 (`docker compose version`)
- GNU Make (для коротких команд; усе можна робити й голим `docker compose`)

Локально ставити Python, uv, Node чи pnpm **не потрібно** — усе живе в контейнерах.
Вони знадобляться, лише якщо запускати застосунки поза Docker.

## Швидкий старт

```bash
make env                 # .env з .env.example + згенерований JWT_SECRET_KEY
make up                  # docker compose up -d (dev-режим із hot reload)
make migrate             # alembic upgrade head
```

> `make env`, а не `cp .env.example .env`: копія лишає `JWT_SECRET_KEY` порожнім,
> і тоді API щоразу генерує тимчасовий секрет — токени не переживають рестарт.

Після старту:

| Сервіс          | URL                             |
| --------------- | ------------------------------- |
| Фронтенд        | http://localhost:3000           |
| API             | http://localhost:8000           |
| Health-check    | http://localhost:8000/health    |
| OpenAPI (Swagger) | http://localhost:8000/docs    |

http://localhost:3000 відкриє форму входу. Зареєструйтеся, і одразу потрапите до
списку фільтрів — далі створення, редагування, вмикання й видалення. Якщо
реєстрація проходить, значить увесь ланцюг web → api → (postgres, redis) працює.

Швидка перевірка самого бекенду, без UI: `make health`.

Щоб оголошення почали приходити в Telegram, потрібен токен бота: створіть бота
в [@BotFather](https://t.me/BotFather), покладіть `TELEGRAM_BOT_TOKEN` у `.env`,
`docker compose up -d bot` — і на сторінці «Сповіщення» натисніть «Підключити
Telegram». Без токена решта стека працює як завжди (див.
[«Telegram: прив'язка й доставка»](#telegram-привязка-й-доставка)).

> **Порти зайняті?** `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `API_PORT`, `WEB_PORT`
> у `.env` міняють лише хостову сторону — всередині docker-мережі порти незмінні.

### Корисні команди

```bash
make help        # усі команди зі описом
make up-build    # підняти з перезбіркою образів
make ps          # статус сервісів
make logs        # логи всіх сервісів (є ще logs-api / logs-worker / logs-beat / logs-bot)
make health      # curl до /health
make down        # зупинити (дані в томах лишаються)
make clean       # зупинити І знести томи — дані буде втрачено
```

## Health-check

`GET /health` не заглушка: він реально відкриває з'єднання з БД (`SELECT 1`) і
пінгує Redis, обидва — паралельно й із таймаутом. Поки все живе — HTTP 200;
щойно якась залежність відвалюється — HTTP 503 і `status: "degraded"`.

```json
{
  "status": "ok",
  "environment": "local",
  "version": "0.1.0",
  "components": {
    "database": { "status": "ok", "latency_ms": 1.38, "error": null },
    "redis": { "status": "ok", "latency_ms": 0.27, "error": null }
  }
}
```

Цей же ендпоінт використовує Docker healthcheck сервісу `api`.

## API

Повний контракт — у Swagger на http://localhost:8000/docs (саме з цієї схеми
фронтенд генерує клієнт, тому в ній є описи, приклади й теги).

| Метод | Шлях | Що робить |
| --- | --- | --- |
| `POST` | `/auth/register` | Реєстрація за email + паролем (argon2id) |
| `POST` | `/auth/login` | Пара токенів: короткий access + довгий refresh |
| `POST` | `/auth/refresh` | Обмін refresh на **нову пару**; старий гаситься |
| `POST` | `/auth/logout` | Відкликає access і (якщо переданий) refresh |
| `GET` | `/me` | Профіль поточного користувача |
| `GET` | `/filters` | Список **своїх** фільтрів |
| `POST` | `/filters` | Створити фільтр |
| `GET` | `/filters/{id}` | Один фільтр |
| `PUT` | `/filters/{id}` | Оновити |
| `PATCH` | `/filters/{id}/active` | Увімкнути/вимкнути — окремий маршрут, бо це найчастіша дія |
| `DELETE` | `/filters/{id}` | Видалити |
| `GET` | `/channels` | Канали сповіщень користувача |
| `POST` | `/channels/telegram/link-token` | Одноразовий код + deep link `https://t.me/<bot>?start=…` |
| `POST` | `/channels/{id}/test` | Тестове повідомлення в канал |
| `DELETE` | `/channels/{id}` | Від'єднати канал |
| `GET` | `/notifications` | Історія сповіщень: що надсилали і що з тим оголошенням стало потім |
| `GET` | `/dictionaries/regions` | 25 областей України |
| `GET` | `/dictionaries/regions/{id}/cities` | Міста області (усі, а не перші 30) |
| `GET` | `/dictionaries/cities/{id}/districts` | Райони міста |
| `GET` | `/dictionaries/categories` | Дерево категорій OLX (2202 вузли) |

### Автентифікація

JWT у заголовку `Authorization: Bearer <access_token>`. Access живе 15 хвилин,
refresh — 30 днів; обидва строки задаються env-змінними.

Відкликання (`logout`, ротація refresh) працює через denylist у Redis за `jti`
токена: запис живе рівно до `exp` і зникає сам. Якщо Redis недоступний,
перевірка відкликання пропускається (fail-open) — інакше його падіння миттєво
розлогінило б усіх; вікно зловживання обмежене строком життя access-токена.

### Ізоляція користувачів

Кожен запит до `/filters/*`, `/channels/*` і `/notifications` перевіряє
власника **в самому `WHERE`**. Чужий фільтр чи канал дає **404, а не 403**: 403
підтверджував би, що об'єкт існує, і дозволяв би перебором id вивчати чужі
дані. Те саме правило й для звуження історії: `GET /notifications?filter_id=`
з чужим id — 404, а не порожня сторінка. На це є окремі тести.

### Формат помилок

Один конверт на всі відповіді — з машиночитним `code`:

```json
{
  "error": {
    "code": "filter_not_found",
    "message": "Фільтр не знайдено",
    "details": null
  }
}
```

`details` заповнюється для помилок валідації: `[{"field": "params.price_to", "message": "..."}]`.

### Параметри фільтра (`params`)

JSONB зі схемою, звіреною з розвідкою внутрішнього API OLX
(`docs/olx-api/README.md`, §3.1): `query`, `category_id`, `region_id`,
`city_id`, `district_id`, `price_from`, `price_to`, `currency`, `state`,
`owner_type`, `sort_by`. Додаткові ключі дозволені, але лише у формі
категорійних фільтрів OLX (`filter_enum_*`, `filter_float_*`) — бо OLX **мовчки
ігнорує невідомі параметри**, і без цієї перевірки одруківка в назві тихо
осідала б у БД, а фільтр працював би ширше, ніж очікує користувач.

## Клієнт до OLX

`apps/api/app/olx/` — рівень доступу до внутрішнього JSON API OLX: пошук,
одне оголошення, пагінація, довідники, типізовані моделі відповіді. Без Celery
і без БД — це бібліотека, якою користуються задачі воркера й `/dictionaries/*`.

```python
from app.olx import OlxClient, OfferLiveness

async with OlxClient() as olx:
    page = await olx.search(params, limit=50)   # page.offers — лише органіка
    check = await olx.check_offer(930202706)    # active / gone (410) / unknown (404)
    cities = await olx.fetch_cities(25)         # усі 1189, а не перші 30
```

Три речі, які легко зламати, не помітивши, тому вони під тестами:

- **Транспорт.** HTTP/2 → 403 від CloudFront. Але й `http2=False` замало:
  WAF ріже ще й ALPN у TLS ClientHello та бібліотечний `User-Agent`
  (`app/olx/tls.py` — таблиця живих замірів).
- **Мапінг параметрів.** OLX **мовчки ігнорує невідомі параметри**, тож помилка
  в імені виглядає як робочий фільтр. Перекладає `FilterParams` → OLX один
  модуль `app/olx/params.py`, і тести звіряють зібраний URL зі зразком розвідки.
- **Промо.** `limit` стосується лише органічної видачі: `limit=50` повертає 65
  елементів, а `metadata.promoted` — це індекси в `data[]`, не id.
- **Обрізаний довідник міст.** Без явного `limit` `/geo-encoder/…/cities/`
  віддає 30 записів (у Львівській області їх 1917), а `offset` при цьому **не
  працює** — гортати сторінками неможливо. Тому один запит із великим `limit`
  і подвоєння, поки сторінка повна.

## Довідники OLX

`/dictionaries/*` — області, міста, райони й дерево категорій для форми
фільтра. Проксі через наш бекенд, бо з браузера OLX недосяжний: CORS і WAF.
Ендпоінти під автентифікацією — публічність даних не привід тримати відкритий
проксі до чужого API.

Джерело даних не одне, і відповідь про це чесно каже полем `source`:

| `source` | Що це означає |
| --- | --- |
| `cache` | Свіжий запис у Redis (`DICTIONARY_CACHE_TTL_SECONDS`, 7 днів) |
| `olx` | Кеш протух або порожній — сходили в OLX і оновили |
| `stale_cache` | OLX не відповів; віддаємо протухле, бо порожній селект гірший |
| `snapshot` | Кешу теж немає: `apps/api/app/olx/data/*.json`, закомічені в репо |

Снімок — це не «про всяк випадок»: після `make clean` кеш порожній, і якби в
цей момент OLX не відповідав, форма лишилася б **без категорій узагалі**.
Оновлює його людина, а не розклад — дерево категорій вишкрібається з HTML, і
зламаний розбір має впасти комусь на очі:

```bash
make refresh-dictionaries   # потім обов'язково: git diff
```

**Міст у снімку немає навмисно** — 29 798 записів, ~2.8 МБ. Якщо OLX
недоступний і кеш порожній, `/dictionaries/regions/{id}/cities` віддає 503, а
форма перемикає поле «Місто» на ручне введення id.

Наслідок для розробки: на **холодному** кеші перше відкриття `/filters/new`
займає кілька секунд (сторінка категорій — 3.3 МБ), далі все з Redis.

## Тести

```bash
make test          # pytest у контейнері
make test-verbose  # те саме, з переліком тестів
make test-live     # тести, які реально ходять в OLX (маркер `live`)
```

Тести працюють проти **справжньої** PostgreSQL (окрема база `<POSTGRES_DB>_test`,
створюється сама), схему розгортає та сама Alembic-міграція, що й на проді, а
кожен тест відкочується транзакцією. Redis підмінений на `fakeredis`.

Тести клієнта до OLX — офлайн, проти справжніх відповідей, збережених розвідкою
в `docs/olx-api/samples/` (у контейнер вони монтуються окремим томом). Живі
запити в OLX позначені маркером `live` і **виключені з `make test`**: чужий
продакшн не має отримувати трафік з кожного прогону тестів.

Поза Docker: `cd apps/api && uv run pytest`, задавши `TEST_DATABASE_URL`.

## Черги й опитування фільтрів

`worker`, `beat` і `bot` — це той самий образ, що й `api`, лише з іншою командою
запуску. У розкладі три задачі: `schedule_due_filters` (те, заради чого існує
сервіс), `deliver_pending_notifications` (доставка знайденого) і
`track_known_listings` (що з уже знайденого ще живе).

```
beat  ──10 с──▶ schedule_due_filters  ──▶ по задачі poll_filter на кожен фільтр
                                              │
                                              ├─ лок на filter_id (Redis, TTL)
                                              ├─ слот «можна в OLX» (глобальний ліміт)
                                              ├─ GET /api/v1/offers/ (created_at:desc, 50)
                                              ├─ listings + photos + snapshots
                                              ├─ filter_matches  ← що нове ДЛЯ ФІЛЬТРА
                                              └─ notifications (pending)  → доставка окремою задачею
```

Планувальник свідомо ставить **окрему задачу на кожен фільтр**: одна велика,
яка обходить усіх послідовно, зупинялася б на першому повільному.

```bash
make logs-beat     # "Scheduler: Sending due task schedule-due-filters"
make logs-worker   # "Фільтр 1 «Смартфони»: сторінок=1, оголошень=50, ... сповіщень=3"
```

### Що вважається новим

Чотири незалежні рубежі — детально в докстрінгу `app/services/polling.py`:

1. **Новизна пофільтрова.** Орієнтир — `filter_matches`, а не наявність рядка в
   `listings`: оголошення може вже бути в базі через чужий фільтр і при цьому
   бути новим для цього.
2. **Відсічка за віком** (`LISTING_MAX_AGE_DAYS`). OLX сортує видачу за часом
   **підняття**, тож половина «найновішого» — старі оголошення, які щойно
   підняли. Без цієї відсічки користувач отримав би підняття трирічної давнини.
3. **Перший прохід нічого не шле.** Новий фільтр знаходить 50 давно існуючих
   оголошень; надіслати їх усі означає, що бота вимкнуть у першу ж хвилину.
   Перший прохід тихо засіває `filter_matches`.
4. **Повторна відправка неможлива структурно** — `UNIQUE (filter_id, listing_id)`
   на `notifications`.

Опитування дочитує наступну сторінку, поки найстаріше оголошення поточної
лишається невідомим (до `OLX_MAX_PAGES_PER_POLL` і жорсткої стелі `offset ≤ 1000`).

### Трекінг стану: що зникло і що подешевшало

Видача показує лише активні оголошення і лише свіжу голову стрічки: те, що з
неї випало, опитування більше не побачить ніколи — ні зникнення, ні зниження
ціни. Тому окремий прохід перевіряє **вже відомі** оголошення поштучно,
`GET /api/v1/offers/{id}/`, і розрізняє три відповіді (`docs/olx-api/README.md`, §7):

```
beat ──5 хв──▶ track_known_listings ──▶ лок на прохід + бюджет LISTING_TRACKER_BATCH_SIZE
                                             │
                                             ├─ 200 → поля + last_seen_at, зліпок ЯКЩО змінилось
                                             ├─ 410 → status=removed, removed_at=now()
                                             └─ 404 → status=unknown (НЕ removed: id міг не існувати)
```

⚠️ Тут **один запит на кожне оголошення**, а не один на 50, як в опитуванні —
тобто задача здатна рознести трафік у рази. Її стримують чотири речі:

1. **Пріоритет сповіщеним.** Спершу оголошення, про які користувачеві справді
   писали (є рядок у `notifications`) — саме про них він спитає «а воно ще
   продається?». Решта перевіряється тим, що лишилось від бюджету.
2. **Бюджет на прохід** (`LISTING_TRACKER_BATCH_SIZE`), а не «перевірити все,
   що набралося».
3. **Крок росте з віком**: перша доба — кожні 30 хв, перший тиждень — кожні
   6 год, перший місяць — раз на добу, далі — раз на тиждень. Оголошення, яке
   щойно бачили у видачі, не перевіряється взагалі: воно і так свіже в базі.
4. **Той самий слот запитів**, що й в опитуванні, — і береться він на кожен
   запит окремо. Опитування важливіше (воно знаходить нове, трекінг лише
   уточнює старе), тому одна смуга лишається під нього, а трекінг при зайнятих
   слотах просто закінчує прохід достроково.

Сповіщень про зміну ціни задача **не створює**: `UNIQUE (filter_id, listing_id)`
на `notifications` — це механізм «більше про це оголошення не нагадуємо», і
другий рядок туди не влізе. Історія змін лежить у `listing_snapshots`.

```bash
make logs-worker   # "Трекінг: запитів=25, активних=21, зникло=3, невідомих=1, зліпків=4, помилок=0"
```

### Історія сповіщень: що надсилали і що з тим стало

`GET /notifications` — те, що бачить користувач у розділі «Історія». У кожному
рядку **два зрізи одного оголошення**: яким воно є зараз (активне чи знято, за
скільки продається) і яким було на момент сповіщення. Друге береться з
найсвіжішого `listing_snapshots` **не пізніше** за `notifications.created_at` —
саме тому трекінг і пише зліпки.

Головне в реалізації — один запит на сторінку, а не один на рядок:

```sql
LEFT JOIN LATERAL (SELECT ... FROM listing_snapshots
                   WHERE listing_id = n.listing_id AND captured_at <= n.created_at
                   ORDER BY captured_at DESC LIMIT 1) ON true
```

Postgres виконує це пошуком по `ix_listing_snapshots_listing_id_captured_at` і
бере рівно один рядок на оголошення; так само дістається перше фото. Прапорці
`price_changed` / `description_changed` рахує теж SQL — за ними ще й
фільтрують, а фільтрувати вже завантажену сторінку означало б зламати
пагінацію.

Фільтри: `filter_id`, `listing_status` (active/removed/unknown), `changed`
(any/price/description), `delivery_status`, `limit`/`offset`.

⚠️ `failure: "no_channel"` — це **не** збій сервісу. Так виглядає історія
кожного, хто ще не підключив Telegram (доставка позначає такі сповіщення
`failed`, інакше черга росла б вічно), тому UI показує їх підказкою «підключіть
канал», а не червоною помилкою. Причина віддається машиночитно, щоб фронтенд
не порівнював тексти повідомлень.

### Ввічливість до OLX

Три незалежні обмежувачі: пауза між запитами всередині `OlxClient`, рознесення
задач у часі при постановці в чергу (i-й фільтр стартує через i×2 с) і
глобальна межа одночасних запитів на весь воркер (`OLX_MAX_CONCURRENT_REQUESTS`,
слоти в Redis) — спільна для опитування й трекінгу. Фільтр, який падає раз за
разом, пригальмовується бекофом, а `last_checked_at` оновлюється навіть після
невдачі — інакше зламаний фільтр опитувався б у нескінченному циклі.

## Telegram: прив'язка й доставка

Останній крок MVP: користувач прив'язує Telegram і починає отримувати нові
оголошення.

```
веб  ──POST /channels/telegram/link-token──▶  одноразовий код (15 хв)
                                                     │  deep link
                                                     ▼
людина ──/start <token>──▶  bot (long polling)  ──▶ telegram_accounts.chat_id
                                                    notification_channels (telegram, active)

beat ──15 с──▶ deliver_pending_notifications
                    ├─ лок на всю чергу (Redis, TTL)
                    ├─ по одному: SELECT … FOR UPDATE SKIP LOCKED
                    ├─ sendPhoto/sendMessage (HTML, ретраї, 429, темп на чат)
                    └─ sent / failed + sent_at + error  ← фіксується одразу
```

**Бот — окремий сервіс, long polling.** Вебхук потребує публічного HTTPS-домену,
polling працює з коробки. Уся обробка повідомлень — у `app/telegram/handlers.py`,
тож перехід на вебхук колись торкнеться лише `app/bot.py`.

**Без токена нічого не падає.** `TELEGRAM_BOT_TOKEN` порожній — сервіс `bot`
чесно виходить із поясненням у лозі (код 0, без рестарт-циклу), задача доставки
пише попередження й пропускає цикл, `POST /channels/{id}/test` віддає 503
`telegram_not_configured`. Решта стека працює як завжди, сповіщення
накопичуються `pending`.

**Формат повідомлення** (`app/telegram/messages.py`): заголовок, ціна з
позначкою «договірна», місто й район, приватна особа чи компанія, час, назва
фільтра, обрізаний опис, посилання й перше фото (`{width}x{height}` → 1000×1000).
Розмітка **HTML**, а не Markdown: у заголовках OLX регулярно трапляються `<`,
`&` і `_`, і в HTML екранувати треба рівно три символи замість чотирнадцяти.
Неекранований заголовок — це не «трохи негарно», а `can't parse entities`, тобто
сповіщення, яке не дійшло.

**Що робиться з відмовами Telegram** (`app/telegram/transport.py` перекладає
статус у рішення):

| Відповідь | Рішення |
| --- | --- |
| 429 з `retry_after` | Чекаємо рівно стільки, скільки просять. Якщо довше за `TELEGRAM_MAX_RETRY_AFTER_SECONDS` — лишаємо `pending` до наступного циклу, а не тримаємо процес воркера |
| 403 (заблокували бота), «chat not found» | Канал **деактивується**, сповіщення → `failed`. Решта черги цього користувача цього проходу не чіпається |
| Мережа, 5xx | Ретраї з бекофом 1→2→4 с; коли спроби скінчилися — `failed` із текстом помилки |
| 400 на фото | Те саме повідомлення йде текстом: втратити сповіщення через картинку безглуздо |
| 401 (зіпсований токен) | Прохід зупиняється; чужі канали не вимикаються — це наша поломка конфігурації |

**Двічі одне й те саме не надсилається.** Рядок береться під лок і його статус
фіксується **одразу після відправки**, а не в кінці пачки: падіння процесу
посеред проходу коштує щонайбільше одного повтору, а не всієї черги. Зверху —
`UNIQUE (filter_id, listing_id)` на `notifications` з попередньої задачі.

**Темп.** Пауза між повідомленнями в один чат (`TelegramSender`) і стеля
`TELEGRAM_MAX_MESSAGES_PER_CHAT_PER_RUN` на прохід: пачка з тридцяти новинок
приходить порціями, а не обстрілом на 429.

Користувач без активного каналу отримує `failed` з поясненням, а не вічний
`pending`: інакше в день підключення Telegram на нього вивалилася б уся історія.

```bash
make logs-bot      # "Бот @… запущений: long polling" або чому не запустився
make logs-worker   # "Доставка: надіслано=3, невдало=0, відкладено=0, каналів вимкнено=0"
```

## Міграції

Alembic налаштований на async engine. Уся схема створюється однією початковою
міграцією; опис сутностей і зв'язків — у [`docs/schema.md`](docs/schema.md).

```bash
make migration m="add users table"   # alembic revision --autogenerate
make migrate                         # alembic upgrade head
make downgrade                       # alembic downgrade -1
```

Щоб `--autogenerate` бачив нову модель, її треба імпортувати в
`apps/api/app/models/__init__.py`.

## Лінтери

```bash
make lint        # обидва застосунки
make lint-api    # ruff check + ruff format --check + mypy (strict)
make lint-web    # eslint + prettier --check + tsc --noEmit
make format      # автоформат обох
```

## Змінні оточення

Усі — у `.env` (шаблон: `.env.example`). Секретів у коді й у комітах немає:
`.env` в `.gitignore`, застосунок читає все через pydantic-settings.

| Змінна | Навіщо |
| ------ | ------ |
| `COMPOSE_PROJECT_NAME` | Префікс імен контейнерів і томів — дозволяє тримати кілька стеків на одному VPS |
| `ENVIRONMENT` | `local`/`dev`/`staging`/`prod`; світиться в логах і `/health` |
| `LOG_LEVEL` | Рівень логування для api, worker і beat |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Ідуть і в контейнер postgres, і в API — з них збирається DSN |
| `POSTGRES_HOST_PORT` | Порт postgres на хості (тільки dev, для psql/GUI) |
| `REDIS_DB` | Номер бази Redis для брокера й кешу |
| `REDIS_HOST_PORT` | Порт redis на хості (тільки dev, для redis-cli) |
| `API_PORT` | Порт API на хості |
| `CORS_ORIGINS` | Origin-и, яким дозволено CORS; кілька — через кому |
| `FILTER_SCHEDULER_INTERVAL_SECONDS` | Крок сітки планувальника: як часто beat питає «кому пора» (не плутати з періодичністю самого фільтра) |
| `OLX_MAX_PAGES_PER_POLL` | Скільки сторінок максимум дочитувати за прохід, поки найстаріше оголошення сторінки невідоме |
| `OLX_MAX_CONCURRENT_REQUESTS` | Глобальна межа одночасних запитів до OLX на весь воркер |
| `LISTING_MAX_AGE_DAYS` | Вторинна відсічка новизни: старше — не привід для сповіщення, навіть якщо фільтр бачить його вперше |
| `LISTING_TRACKER_INTERVAL_SECONDS` | Як часто beat запускає перевірку стану вже відомих оголошень |
| `LISTING_TRACKER_BATCH_SIZE` | Бюджет проходу трекінгу: тут один запит на КОЖНЕ оголошення, тож це пряма ціна задачі в запитах до OLX |
| `TELEGRAM_BOT_TOKEN` | Токен бота від @BotFather. Порожній припустимий: бот не стартує, доставка пропускає цикли, решта стека працює |
| `TELEGRAM_BOT_USERNAME` | @username бота для deep link. Не заданий — застосунок спитає Telegram сам (`getMe`) і запам'ятає |
| `NOTIFICATION_DELIVERY_INTERVAL_SECONDS` | Як часто beat запускає розсилку накопичених сповіщень |
| `TELEGRAM_MAX_MESSAGES_PER_CHAT_PER_RUN` | Стеля повідомлень в один чат за прохід; решта чекає наступного циклу |
| `JWT_SECRET_KEY` | Секрет підпису JWT. `make env` генерує його при створенні `.env`. Порожній припустимий лише при `ENVIRONMENT=local/dev` (тоді генерується тимчасовий і токени вмирають на рестарті); на `staging`/`prod` застосунок без нього не стартує |
| `ACCESS_TOKEN_TTL_SECONDS` | Строк життя access-токена (900 = 15 хв) |
| `REFRESH_TOKEN_TTL_SECONDS` | Строк життя refresh-токена (2592000 = 30 днів) |
| `MAX_ACTIVE_FILTERS_PER_USER` | Ліміт одночасно активних фільтрів на користувача |
| `MIN_CHECK_INTERVAL_SECONDS` | Нижня межа періодичності перевірки (180 с) |
| `OLX_BASE_URL` | Базовий URL API OLX (міняти хіба що на тестовий стенд) |
| `OLX_TIMEOUT_SECONDS` | Таймаут запиту в OLX |
| `OLX_MIN_REQUEST_INTERVAL_SECONDS` | Мінімальна пауза між запитами одного клієнта до OLX |
| `OLX_MAX_RETRIES` | Скільки разів повторити запит після 5xx/429/мережевого збою |
| `DICTIONARY_CACHE_TTL_SECONDS` | Скільки довідник вважається свіжим (7 днів) |
| `DICTIONARY_CACHE_RETENTION_SECONDS` | Скільки він лежить у Redis як резерв (90 днів) |
| `WEB_PORT` | Порт фронтенду на хості |
| `NEXT_PUBLIC_API_URL` | URL API так, як його бачить **браузер**. Вшивається в бандл на збірці → після зміни треба `docker compose build web` |
| `API_INTERNAL_URL` | URL API так, як його бачить **контейнер web** (server-side fetch у docker-мережі) |

Хости й порти самих `postgres`/`redis` усередині мережі задані в `docker-compose.yml`
константами — у `.env` їх немає навмисно, щоб не було двох джерел правди.

## Dev vs prod

Compose автоматично підхоплює `docker-compose.override.yml`, тому локально
`docker compose up` — це завжди dev-режим: код змонтований томом, uvicorn з
`--reload`, Celery перезапускається через `watchfiles`, Next.js у dev-режимі,
порти postgres і redis прокинуті на хост.

На сервері override треба вимкнути явно:

```bash
docker compose -f docker-compose.yml up -d --build   # або: make prod-up
```

Тоді збираються `prod`-стадії образів: API під non-root користувачем, Next.js —
standalone-збірка на `node server.js`.

## Що далі

MVP замкнений: фільтр → опитування OLX → нове оголошення → повідомлення в
Telegram. Далі напрошується:

- історія сповіщень у веб-інтерфейсі (`notifications` уже все зберігають)
- дедуплікація перепостів (`description_normalized`, `phash` — колонки готові)
- сповіщення про зміну ціни: історія вже пишеться (`listing_snapshots`, трекінг
  стану), бракує саме доставки — а для неї потрібна окрема таблиця, бо
  `UNIQUE (filter_id, listing_id)` у `notifications` другого рядка не дасть
- довідники категорій і регіонів як власні ендпоінти-проксі — щоб у формі
  фільтра з'явилися списки замість числових id
