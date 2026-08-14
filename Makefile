.DEFAULT_GOAL := help
SHELL := /bin/bash

COMPOSE      := docker compose
COMPOSE_PROD := docker compose -f docker-compose.yml
API          := $(COMPOSE) exec api
API_RUN      := $(COMPOSE) run --rm --no-deps api
WEB_RUN      := $(COMPOSE) run --rm --no-deps web

.PHONY: help env vapid-keys up up-build down restart logs logs-api logs-worker logs-beat logs-bot ps \
        mail health migrate migration downgrade shell psql redis-cli \
        test test-verbose test-live generate-api refresh-dictionaries \
        lint lint-api lint-web format typecheck check clean

help: ## Показати цей список команд
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

# ────────────────────────────── Оточення ──────────────────────────────
env: ## Створити .env з .env.example і згенерувати JWT_SECRET_KEY (наявний не чіпає)
	@if [ -f .env ]; then \
		echo ".env вже існує — пропускаю"; \
	else \
		cp .env.example .env; \
		secret=$$(openssl rand -hex 32); \
		tmp=$$(mktemp); \
		sed "s|^JWT_SECRET_KEY=.*|JWT_SECRET_KEY=$$secret|" .env > "$$tmp" && mv "$$tmp" .env; \
		echo "Створено .env (JWT_SECRET_KEY згенеровано)"; \
	fi

# ⚠️ Пара VAPID — одна на застосунок. Замінити її після запуску означає зламати
# всі наявні підписки: браузер запам'ятовує публічний ключ у момент підписки, і
# з новим push-сервіс віддає 403. Тому ключі генерує людина один раз і кладе в
# .env, а не застосунок на старті.
vapid-keys: ## Згенерувати пару ключів VAPID для web-push (два рядки в .env)
	@$(API_RUN) python scripts/generate_vapid_keys.py

# ──────────────────────────────── Стек ────────────────────────────────
up: env ## Підняти весь стек у dev-режимі (hot reload)
	$(COMPOSE) up -d

up-build: env ## Те саме, але з перезбіркою образів
	$(COMPOSE) up -d --build

down: ## Зупинити стек (дані в томах лишаються)
	$(COMPOSE) down

restart: ## Перезапустити всі сервіси
	$(COMPOSE) restart

ps: ## Статус сервісів
	$(COMPOSE) ps

logs: ## Логи всіх сервісів
	$(COMPOSE) logs -f

logs-api: ## Логи API
	$(COMPOSE) logs -f api

logs-worker: ## Логи Celery worker
	$(COMPOSE) logs -f worker

logs-beat: ## Логи Celery beat
	$(COMPOSE) logs -f beat

logs-bot: ## Логи Telegram-бота
	$(COMPOSE) logs -f bot

mail: ## Відкрити Mailpit — усі листи, які надіслав dev-стек
	@echo "Mailpit: http://localhost:$${MAILPIT_HTTP_PORT:-8025}"
	@open "http://localhost:$${MAILPIT_HTTP_PORT:-8025}" 2>/dev/null || true

health: ## Перевірити GET /health
	@curl -sS -w "\nHTTP %{http_code}\n" http://localhost:$${API_PORT:-8000}/health

# ────────────────────────────── Міграції ──────────────────────────────
migrate: ## Застосувати всі міграції (alembic upgrade head)
	$(API) alembic upgrade head

migration: ## Створити міграцію: make migration m="add users"
	@test -n "$(m)" || (echo 'Вкажи повідомлення: make migration m="add users"' && exit 1)
	$(API) alembic revision --autogenerate -m "$(m)"

downgrade: ## Відкотити одну міграцію
	$(API) alembic downgrade -1

# ────────────────────────────── Доступ ────────────────────────────────
shell: ## Bash усередині контейнера api
	$(API) bash

psql: ## psql до бази
	$(COMPOSE) exec postgres psql -U $${POSTGRES_USER:-olx} -d $${POSTGRES_DB:-olx_monitor}

redis-cli: ## redis-cli до брокера
	$(COMPOSE) exec redis redis-cli

# ─────────────────────────────── Тести ────────────────────────────────
# Тести працюють з окремою базою `<POSTGRES_DB>_test` на тому ж контейнері
# postgres: створюють її самі, схему розгортають тією ж Alembic-міграцією,
# що й прод, а кожен тест відкочують транзакцією. Робочі дані не чіпаються.
# --build — щоб у образі гарантовано були свіжі dev-залежності (pytest та ін.).
test: ## Тести API (pytest) в контейнері
	$(COMPOSE) run --rm --build api pytest

test-verbose: ## Те саме, але з переліком кожного тесту
	$(COMPOSE) run --rm --build api pytest -v

# Живі запити в OLX (маркер `live`). У `make test` їх немає навмисно: чужий
# продакшн не має отримувати трафік з кожного прогону тестів.
test-live: ## Тести, які реально ходять в OLX (pytest -m live)
	$(COMPOSE) run --rm --build api pytest -m live -v

# ───────────────────────── Клієнт до API ──────────────────────────────
# Типи фронтенду генеруються зі схеми живого API, а не пишуться руками —
# інакше вони мовчки розійдуться з бекендом. Потрібен піднятий `api`.
generate-api: ## Перегенерувати apps/web/src/lib/api/schema.d.ts з /openapi.json
	$(COMPOSE) exec -e OPENAPI_URL=http://api:8000/openapi.json web pnpm generate:api

# ───────────────────────── Довідники OLX ──────────────────────────────
# Снімки в apps/api/app/olx/data/ — резерв на випадок недоступного OLX.
# Оновлює їх людина, а не розклад: дерево категорій вишкрібається з HTML, і
# зламаний розбір має впасти комусь на очі, а не тихо перезаписати снімок.
refresh-dictionaries: ## Оновити снімки довідників OLX (потім — git diff!)
	$(API) python scripts/refresh_olx_dictionaries.py

# ──────────────────────────── Якість коду ─────────────────────────────
lint: lint-api lint-web ## Лінтери на обох застосунках

lint-api: ## ruff + mypy для apps/api
	$(API_RUN) ruff check .
	$(API_RUN) ruff format --check .
	$(API_RUN) mypy

lint-web: ## eslint + prettier + tsc для apps/web
	$(WEB_RUN) pnpm lint
	$(WEB_RUN) pnpm format:check
	$(WEB_RUN) pnpm typecheck

format: ## Автоформат обох застосунків
	$(API_RUN) ruff format .
	$(API_RUN) ruff check --fix .
	$(WEB_RUN) pnpm format

typecheck: ## mypy + tsc
	$(API_RUN) mypy
	$(WEB_RUN) pnpm typecheck

check: lint ## Аліас до lint

# ─────────────────────────────── Прод ─────────────────────────────────
prod-up: ## Підняти стек у prod-режимі (без override)
	$(COMPOSE_PROD) up -d --build

prod-down: ## Зупинити prod-стек
	$(COMPOSE_PROD) down

# ─────────────────────────────── Прибирання ───────────────────────────
clean: ## Знести контейнери РАЗОМ із томами (дані буде втрачено!)
	$(COMPOSE) down -v --remove-orphans
