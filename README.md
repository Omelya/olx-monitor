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
      main.py     # FastAPI-застосунок, CORS, lifespan
      worker.py   # інстанс Celery (entrypoint для worker і beat)
      api/routes/ # ендпоінти (поки лише /health)
      core/       # config, db, redis, logging
      models/     # SQLAlchemy-моделі (див. docs/schema.md)
      tasks/      # Celery-задачі (поки лише heartbeat)
    alembic/      # міграції
  web/            # Next.js 15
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
cp .env.example .env     # або: make env
make up                  # docker compose up -d (dev-режим із hot reload)
```

Після старту:

| Сервіс          | URL                             |
| --------------- | ------------------------------- |
| Фронтенд        | http://localhost:3000           |
| API             | http://localhost:8000           |
| Health-check    | http://localhost:8000/health    |
| OpenAPI (Swagger) | http://localhost:8000/docs    |

Сторінка на http://localhost:3000 робить серверний запит до `GET /health` і показує
стан PostgreSQL і Redis — якщо там зелено, увесь ланцюг web → api → (postgres, redis)
працює.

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

- Перша міграція і моделі БД
- Реальні Celery-задачі замість `heartbeat`
- Автентифікація і бізнес-ендпоінти
