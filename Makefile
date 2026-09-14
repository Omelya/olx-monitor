.DEFAULT_GOAL := help
SHELL := /bin/bash

COMPOSE      := docker compose
# Обидва `-f` обов'язкові: варто задати хоч один, і Compose перестає сам
# підхоплювати docker-compose.override.yml — саме цього прод і потребує.
COMPOSE_PROD := docker compose -f docker-compose.yml -f docker-compose.prod.yml
# E2e-стек — це звичайний dev-стек плюс сервіс `e2e` і підняті стелі обмеження
# частоти (див. docker-compose.e2e.yml).
COMPOSE_E2E  := docker compose -f docker-compose.yml -f docker-compose.override.yml -f docker-compose.e2e.yml
API          := $(COMPOSE) exec api
API_RUN      := $(COMPOSE) run --rm --no-deps api
# Сервіс М12 — окремий пакет зі своїм pyproject/uv.lock, тому й окрема змінна:
# `$(API_RUN) pytest` про apps/fetcher нічого не знає.
FETCHER_RUN  := $(COMPOSE) run --rm --no-deps fetcher
WEB_RUN      := $(COMPOSE) run --rm --no-deps web
E2E_RUN      := $(COMPOSE_E2E) run --rm --build e2e

.PHONY: help env vapid-keys up up-build down restart logs logs-api logs-worker logs-beat logs-bot ps \
        mail health health-fetcher migrate migration downgrade shell psql redis-cli admin-grant \
        logs-fetcher up-flaresolverr logs-flaresolverr \
        test test-verbose test-web test-live test-fetcher test-e2e test-e2e-report seed-e2e-dictionaries \
        generate-api refresh-dictionaries \
        lint lint-api lint-fetcher lint-web lint-e2e format typecheck check clean \
        prod-pull prod-migrate prod-up prod-down prod-logs prod-ps prod-health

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

logs-fetcher: ## Логи сервісу M12 (обхід антибот-перевірки)
	$(COMPOSE) logs -f fetcher

# 🔴 Важкий рушій піднімається ОКРЕМО і свідомо: образ 778 МБ, а під запитом
# Chromium бере 619–643 МБ (вимір #940). Саме тому він за профілем і не
# стартує зі звичайним `make up` — розбір у docstring apps/fetcher/fetcher/transport.py.
up-flaresolverr: ## Підняти M12 на рушії, що виконує JS (профіль flaresolverr)
	FETCHER_ENGINE=flaresolverr \
	FETCHER_FLARESOLVERR_URL=http://flaresolverr:8191 \
	$(COMPOSE) --profile flaresolverr up -d flaresolverr fetcher

logs-flaresolverr: ## Логи рушія, що виконує JS
	$(COMPOSE) --profile flaresolverr logs -f flaresolverr

mail: ## Відкрити Mailpit — усі листи, які надіслав dev-стек
	@echo "Mailpit: http://localhost:$${MAILPIT_HTTP_PORT:-8025}"
	@open "http://localhost:$${MAILPIT_HTTP_PORT:-8025}" 2>/dev/null || true

health: ## Перевірити GET /health
	@curl -sS -w "\nHTTP %{http_code}\n" http://localhost:$${API_PORT:-8000}/health

# 🔴 Через `exec api`, а не `curl` з хоста, — і це не незручність, а суть:
# сервіс М12 порт назовні НЕ публікує (відкритий `POST /fetch` = відкритий
# проксі), тож із хоста до нього дороги немає й бути не повинно.
health-fetcher: ## Перевірити GET /health сервісу M12 (зсередини мережі)
	@$(COMPOSE) exec -T api python -c "import urllib.request as u; print(u.urlopen('http://fetcher:8100/health', timeout=5).read().decode())"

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

# Єдиний спосіб завести ПЕРШОГО суперадміна: правил `app/services/roles.py`
# («міняє лише суперадмін») усередині продукту нема кому задовольнити, поки
# суперадмінів нуль. Скрипт ці правила обходить свідомо — розбір у його
# докстрінгу. Ним же доступ повертають, якщо всіх випадково розжалували.
admin-grant: ## Виставити роль: make admin-grant email=me@example.com role=superadmin
	@test -n "$(email)" -a -n "$(role)" \
		|| (echo 'Вкажи обидва: make admin-grant email=me@example.com role=superadmin' && exit 1)
	$(API) python scripts/grant_role.py "$(email)" "$(role)"

# ─────────────────────────────── Тести ────────────────────────────────
# Тести працюють з окремою базою `<POSTGRES_DB>_test` на тому ж контейнері
# postgres: створюють її самі, схему розгортають тією ж Alembic-міграцією,
# що й прод, а кожен тест відкочують транзакцією. Робочі дані не чіпаються.
# --build — щоб у образі гарантовано були свіжі dev-залежності (pytest та ін.).
test: ## Тести API (pytest) в контейнері
	$(COMPOSE) run --rm --build api pytest

test-verbose: ## Те саме, але з переліком кожного тесту
	$(COMPOSE) run --rm --build api pytest -v

# Вбудований тест-раннер Node (`node --test`) і його ж стирання типів: чисті
# функції фронтенду перевіряються без окремого фреймворку й без збірки. Що саме
# сюди годиться — у `apps/web/test/resolve-alias.mjs`.
test-web: ## Юніт-тести фронтенду (node --test)
	$(WEB_RUN) pnpm test

# Живі запити в OLX (маркер `live`). У `make test` їх немає навмисно: чужий
# продакшн не має отримувати трафік з кожного прогону тестів.
test-live: ## Тести, які реально ходять в OLX (pytest -m live)
	$(COMPOSE) run --rm --build api pytest -m live -v

# Тести сервісу М12. Ні бази, ні Redis не потрібно: Redis підміняється
# fakeredis, а «зовнішній сайт» — це підставний HTTP-сервер на локальному порту
# всередині того самого контейнера (apps/fetcher/tests/stand.py). У чужий
# продакшн цей прогін не ходить взагалі.
test-fetcher: ## Тести сервісу M12 (pytest у контейнері fetcher)
	$(COMPOSE) run --rm --build --no-deps fetcher pytest

# ────────────────────────── E2e (Playwright) ──────────────────────────
# Усе — в контейнері: браузера на хості не потрібно. Три кроки перед самим
# прогоном, і кожен потрібен:
#   1) стек піднятий і схема свіжа — інакше тести падають на порожній базі;
#   2) кеш довідників наповнений — інакше форма фільтра піде за категоріями і
#      містами в ЖИВИЙ OLX (див. scripts/seed_e2e_dictionaries.py);
#   3) `--build` — щоб образ з тестами був не вчорашній.
# Готовність Next і прогрів маршрутів робить сам Playwright (global-setup).
#
# ⚠️ Піднімає стелі обмеження частоти на `api` (прогін реєструє десятки
# користувачів з однієї адреси). `make up` повертає звичайні налаштування.
test-e2e: env ## E2e-тести фронтенду (Playwright у контейнері)
	$(COMPOSE_E2E) up -d --wait postgres redis api web
	$(COMPOSE_E2E) exec -T api alembic upgrade head
	$(COMPOSE_E2E) exec -T api python scripts/seed_e2e_dictionaries.py
	$(E2E_RUN)

seed-e2e-dictionaries: ## Наповнити кеш довідників (щоб форма не ходила в живий OLX)
	$(COMPOSE) exec api python scripts/seed_e2e_dictionaries.py

# Звіт лишається на хості (apps/e2e/playwright-report) — його змонтовано томом,
# тож дивитися можна будь-яким браузером, без Node на машині.
test-e2e-report: ## Показати шлях до HTML-звіту останнього прогону
	@echo "HTML-звіт: apps/e2e/playwright-report/index.html"
	@echo "Відкрити:  open apps/e2e/playwright-report/index.html"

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
lint: lint-api lint-fetcher lint-web lint-e2e ## Лінтери на всіх застосунках

lint-api: ## ruff + mypy для apps/api
	$(API_RUN) ruff check .
	$(API_RUN) ruff format --check .
	$(API_RUN) mypy

lint-fetcher: ## ruff + mypy для apps/fetcher (сервіс M12)
	$(FETCHER_RUN) ruff check .
	$(FETCHER_RUN) ruff format --check .
	$(FETCHER_RUN) mypy

lint-web: ## eslint + prettier + tsc для apps/web
	$(WEB_RUN) pnpm lint
	$(WEB_RUN) pnpm format:check
	$(WEB_RUN) pnpm typecheck

# Окремого eslint у e2e немає навмисно: тут немає ні React, ні Next, а типи
# Playwright ловлять помилковий селектор надійніше за будь-яке правило лінтера.
lint-e2e: ## prettier + tsc для apps/e2e
	$(COMPOSE_E2E) run --rm --no-deps e2e pnpm format:check
	$(COMPOSE_E2E) run --rm --no-deps e2e pnpm typecheck

format: ## Автоформат усіх застосунків
	$(API_RUN) ruff format .
	$(API_RUN) ruff check --fix .
	$(FETCHER_RUN) ruff format .
	$(FETCHER_RUN) ruff check --fix .
	$(WEB_RUN) pnpm format
	$(COMPOSE_E2E) run --rm --no-deps e2e pnpm format

typecheck: ## mypy + tsc
	$(API_RUN) mypy
	$(FETCHER_RUN) mypy
	$(WEB_RUN) pnpm typecheck
	$(COMPOSE_E2E) run --rm --no-deps e2e pnpm typecheck

check: lint ## Аліас до lint

# ─────────────────────────────── Прод ─────────────────────────────────
# Образи збирає CI й кладе в GHCR — тут їх лише тягнуть. Ці цілі викликає
# деплой-скрипт, тому кожна самодостатня; порядок на деплої такий:
#
#   make prod-pull && make prod-migrate && make prod-up && make prod-health
#
# Міграції — окремим кроком ПЕРЕД `up`: інакше свіжий api стартує на старій
# схемі. Потрібен лише живий postgres, і `prod-migrate` піднімає його сам.

prod-pull: ## Завантажити прод-образи з реєстру (IMAGE_TAG з .env)
	$(COMPOSE_PROD) pull

# ⚠️ `</dev/null` тут — не косметика, а виправлення бага, який мовчки обривав
# деплой. `docker compose run` за замовчуванням ПРИЄДНУЄ stdin до контейнера, а
# віддалений скрипт деплою приходить на сервер саме через stdin (`bash -s` у
# кроці «Деплой»). Без перенаправлення контейнер міграції з'їдав решту того
# скрипта — `prod-up`, `prod-health`, перевірку celery, — bash дочитував до EOF
# і виходив із кодом 0. Наслідок: зелений деплой, застосовані міграції й старі
# контейнери, тобто нова схема під старим кодом.
#
# Раніше не вилазило випадково: `upgrade head` на актуальній базі — миттєвий
# no-op, і контейнер устигав вийти раніше, ніж вичерпував буфер stdin. Перший
# деплой зі справжніми міграціями (кілька секунд роботи) дав дренажу час.
#
# `-T` не обов'язковий (TTY в деплої немає й так), але фіксує намір: ця ціль
# не має права чіпати термінал — ні при виклику з пайплайна, ні руками.
prod-migrate: ## Застосувати міграції прод-образом (потрібен лише postgres)
	$(COMPOSE_PROD) run --rm -T migrate </dev/null

# `--remove-orphans` обов'язковий: контейнери сервісів, які зникли з
# compose-файлів (як свого часу caddy), звичайний `up -d` не чіпає — вони
# лишаються жити й тримати свої порти.
prod-up: ## Підняти прод-стек з уже завантажених образів (без збірки)
	$(COMPOSE_PROD) up -d --remove-orphans

prod-down: ## Зупинити прод-стек (дані в томах лишаються)
	$(COMPOSE_PROD) down

prod-ps: ## Статус прод-сервісів
	$(COMPOSE_PROD) ps

prod-logs: ## Логи прод-стека (make prod-logs s=web — окремий сервіс)
	$(COMPOSE_PROD) logs -f $(s)

# Через loopback, а не зсередини мережі: прод-оверлей публікує api і web рівно
# на 127.0.0.1 (див. docker-compose.prod.yml), і перевіряти треба саме ті
# адреси — у web ходить Traefik з хоста через ту саму. Значення мають збігатися
# з `ports:` в оверлеї; тримаємо їх тут змінними, щоб розбіжність було видно.
PROD_API_ADDR := 127.0.0.1:8010
PROD_WEB_ADDR := 127.0.0.1:3030

# Публічну сторону перевіряють ззовні, повз цю ціль: curl -I https://$DOMAIN
# (200 або 307 на /login і валідний TLS від Traefik).
prod-health: ## Перевірити живий стек: /health в API і сторінка web (через loopback)
	@curl -fsS -o /dev/null -w "api  http://$(PROD_API_ADDR)/health → %{http_code}\n" \
		--max-time 10 http://$(PROD_API_ADDR)/health
	@curl -fsS -o /dev/null -w "web  http://$(PROD_WEB_ADDR)/       → %{http_code}\n" \
		--max-time 10 http://$(PROD_WEB_ADDR)/

# ─────────────────────────────── Прибирання ───────────────────────────
clean: ## Знести контейнери РАЗОМ із томами (дані буде втрачено!)
	$(COMPOSE) down -v --remove-orphans
