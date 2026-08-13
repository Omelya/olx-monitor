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
  api/            # FastAPI + Celery worker + beat (один пакет, різні entrypoint-и)
    app/
      main.py     # FastAPI-застосунок, CORS, lifespan, метадані OpenAPI
      worker.py   # інстанс Celery (entrypoint для worker і beat)
      api/
        deps.py   # спільні залежності, зокрема get_current_user
        routes/   # ендпоінти: health, auth, users, filters
      core/       # config, db, redis, logging, security, errors, token_store,
                  # locks (координація воркерів), loop (event loop воркера)
      models/     # SQLAlchemy-моделі (див. docs/schema.md)
      olx/        # клієнт до API OLX: client, params, models, tls, text
      schemas/    # Pydantic: контракт HTTP-шару
      services/   # бізнес-логіка, окремо від маршрутів:
                  # auth, filters, polling (опитування), listings (запис оголошень)
      tasks/      # Celery-задачі: polling (планувальник + прохід), heartbeat
    alembic/      # міграції
    tests/        # pytest + httpx.AsyncClient проти справжньої БД
      olx/        # офлайн-тести клієнта проти зразків docs/olx-api/samples
  web/            # Next.js 15 (App Router) — див. apps/web/README.md
    src/
      app/        # (auth): /login, /register · (app): /filters* · api/auth: Route Handler-и
      components/ # ui/ (shadcn), form/, auth/, filters/
      lib/
        api/      # schema.d.ts (згенерований з /openapi.json) + клієнт + помилки
        auth/     # httpOnly-куки, сесія, оновлення токена
        filters/  # Server Actions і читання фільтрів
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

> **Порти зайняті?** `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `API_PORT`, `WEB_PORT`
> у `.env` міняють лише хостову сторону — всередині docker-мережі порти незмінні.

### Корисні команди

```bash
make help        # усі команди зі описом
make up-build    # підняти з перезбіркою образів
make ps          # статус сервісів
make logs        # логи всіх сервісів (є ще logs-api / logs-worker / logs-beat)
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

### Автентифікація

JWT у заголовку `Authorization: Bearer <access_token>`. Access живе 15 хвилин,
refresh — 30 днів; обидва строки задаються env-змінними.

Відкликання (`logout`, ротація refresh) працює через denylist у Redis за `jti`
токена: запис живе рівно до `exp` і зникає сам. Якщо Redis недоступний,
перевірка відкликання пропускається (fail-open) — інакше його падіння миттєво
розлогінило б усіх; вікно зловживання обмежене строком життя access-токена.

### Ізоляція користувачів

Кожен запит до `/filters/*` перевіряє власника **в самому `WHERE`**. Чужий
фільтр дає **404, а не 403**: 403 підтверджував би, що об'єкт існує, і дозволяв
би перебором id вивчати чужі дані. На це є окремий тест.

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
одне оголошення, пагінація, типізовані моделі відповіді. Без Celery і без БД —
це бібліотека, якою користуються задачі воркера.

```python
from app.olx import OlxClient, OfferLiveness

async with OlxClient() as olx:
    page = await olx.search(params, limit=50)   # page.offers — лише органіка
    check = await olx.check_offer(930202706)    # active / gone (410) / unknown (404)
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

`worker` і `beat` — це той самий образ, що й `api`, лише з іншою командою запуску.
У розкладі дві задачі: `schedule_due_filters` (те, заради чого існує сервіс) і
демонстраційний `heartbeat`, який просто доводить, що ланцюг beat → Redis →
worker живий.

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

### Ввічливість до OLX

Три незалежні обмежувачі: пауза між запитами всередині `OlxClient`, рознесення
задач у часі при постановці в чергу (i-й фільтр стартує через i×2 с) і
глобальна межа одночасних запитів на весь воркер (`OLX_MAX_CONCURRENT_REQUESTS`,
слоти в Redis). Фільтр, який падає раз за разом, пригальмовується бекофом, а
`last_checked_at` оновлюється навіть після невдачі — інакше зламаний фільтр
опитувався б у нескінченному циклі.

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
| `CELERY_HEARTBEAT_INTERVAL_SECONDS` | Період демо-задачі heartbeat |
| `FILTER_SCHEDULER_INTERVAL_SECONDS` | Крок сітки планувальника: як часто beat питає «кому пора» (не плутати з періодичністю самого фільтра) |
| `OLX_MAX_PAGES_PER_POLL` | Скільки сторінок максимум дочитувати за прохід, поки найстаріше оголошення сторінки невідоме |
| `OLX_MAX_CONCURRENT_REQUESTS` | Глобальна межа одночасних запитів до OLX на весь воркер |
| `LISTING_MAX_AGE_DAYS` | Вторинна відсічка новизни: старше — не привід для сповіщення, навіть якщо фільтр бачить його вперше |
| `JWT_SECRET_KEY` | Секрет підпису JWT. `make env` генерує його при створенні `.env`. Порожній припустимий лише при `ENVIRONMENT=local/dev` (тоді генерується тимчасовий і токени вмирають на рестарті); на `staging`/`prod` застосунок без нього не стартує |
| `ACCESS_TOKEN_TTL_SECONDS` | Строк життя access-токена (900 = 15 хв) |
| `REFRESH_TOKEN_TTL_SECONDS` | Строк життя refresh-токена (2592000 = 30 днів) |
| `MAX_ACTIVE_FILTERS_PER_USER` | Ліміт одночасно активних фільтрів на користувача |
| `MIN_CHECK_INTERVAL_SECONDS` | Нижня межа періодичності перевірки (180 с) |
| `OLX_BASE_URL` | Базовий URL API OLX (міняти хіба що на тестовий стенд) |
| `OLX_TIMEOUT_SECONDS` | Таймаут запиту в OLX |
| `OLX_MIN_REQUEST_INTERVAL_SECONDS` | Мінімальна пауза між запитами одного клієнта до OLX |
| `OLX_MAX_RETRIES` | Скільки разів повторити запит після 5xx/429/мережевого збою |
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

- Реальні Celery-задачі замість `heartbeat`: fetcher, який ходить в OLX за
  активними фільтрами
- Прив'язка Telegram і доставка сповіщень
- Фронтенд поверх згенерованого з OpenAPI клієнта
