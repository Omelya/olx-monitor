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
      core/       # config, db, redis, logging, security, errors, token_store
      models/     # SQLAlchemy-моделі (див. docs/schema.md)
      olx/        # клієнт до API OLX: client, params, models, tls, text
      schemas/    # Pydantic: контракт HTTP-шару
      services/   # бізнес-логіка, окремо від маршрутів
      tasks/      # Celery-задачі (поки лише heartbeat)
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

## Черги

`worker` і `beat` — це той самий образ, що й `api`, лише з іншою командою запуску.
У розкладі є одна демонстраційна задача `heartbeat`: раз на 5 хвилин beat ставить
її в чергу, worker виконує й пише рядок у лог. Вона потрібна тільки щоб довести,
що ланцюг beat → Redis → worker живий — наступна хвиля її замінить.

```bash
make logs-beat     # "Scheduler: Sending due task heartbeat-every-5-minutes"
make logs-worker   # "heartbeat: ланцюг beat→worker живий (...)"
```

Період можна скоротити для перевірки: `CELERY_HEARTBEAT_INTERVAL_SECONDS=15` у
`.env`, далі `docker compose up -d beat worker`.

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

- Реальні Celery-задачі замість `heartbeat`: fetcher, який ходить в OLX за
  активними фільтрами
- Прив'язка Telegram і доставка сповіщень
- Фронтенд поверх згенерованого з OpenAPI клієнта
