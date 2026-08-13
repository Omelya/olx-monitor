# apps/web

Фронтенд OLX Monitor: Next.js 15 (App Router), TypeScript у strict-режимі,
Tailwind v4, shadcn/ui, pnpm.

Зазвичай запускається разом з усім стеком: `make up` у корені репо
(див. [README](../../README.md)). Тут описано лише те, що стосується самого
застосунку.

## Запуск поза Docker

```bash
pnpm install
pnpm dev            # http://localhost:3000
```

Потрібен бекенд на `NEXT_PUBLIC_API_URL` (за замовчуванням http://localhost:8000) —
підняти можна через `docker compose up -d api` у корені.

## Клієнт до API

Типи HTTP-шару **не пишуться руками** — вони генеруються з `/openapi.json`
бекенду. Інакше вони неминуче розійдуться з реальним контрактом, і TypeScript
про це не дізнається.

```bash
pnpm generate:api                                        # бекенд на localhost:8000
OPENAPI_URL=http://api:8000/openapi.json pnpm generate:api   # з контейнера web
```

Результат — [`src/lib/api/schema.d.ts`](src/lib/api/schema.d.ts), який
**комітиться**: без нього не збереться production-образ, а бекенда під час
`docker build` немає. Після будь-якої зміни схеми на бекенді команду треба
перезапустити.

Поверх схеми:

- [`src/lib/api/client.ts`](src/lib/api/client.ts) — `openapi-fetch`-клієнт,
  `server-only`;
- [`src/lib/api/server.ts`](src/lib/api/server.ts) — `apiQuery` (читання в RSC)
  і `apiMutate` (Server Actions / Route Handler-и, з оновленням токена на 401);
- [`src/lib/api/errors.ts`](src/lib/api/errors.ts) — розбір конверта помилок
  бекенду в текст і в помилки по полях.

## Автентифікація

Токени лежать у **httpOnly**-куках і до JS у браузері не потрапляють —
`localStorage` доступний будь-якому XSS. Наслідок: у бекенд ходить тільки
серверна частина Next.js.

| Шар             | Файл                 | Роль                                                   |
| --------------- | -------------------- | ------------------------------------------------------ |
| Route Handler-и | `src/app/api/auth/*` | єдине місце, де куки з токенами записуються            |
| Middleware      | `src/middleware.ts`  | редіректи + проактивне оновлення токена перед рендером |
| Сесія           | `src/lib/auth/*`     | читання/запис кук, обмін refresh-токена                |

Бекенд **ротує** refresh-токени (після обміну старий гасне), тому middleware
навмисно не оновлює токен на префетчах Next.js — паралельні обміни одним
токеном вибили б користувача з сесії.

## Скрипти

| Команда             | Що робить                             |
| ------------------- | ------------------------------------- |
| `pnpm dev`          | dev-сервер із hot reload              |
| `pnpm build`        | production-збірка (`standalone`)      |
| `pnpm start`        | запуск production-збірки              |
| `pnpm generate:api` | перегенерувати типи з `/openapi.json` |
| `pnpm lint`         | ESLint                                |
| `pnpm typecheck`    | `tsc --noEmit`                        |
| `pnpm format`       | Prettier --write                      |
| `pnpm format:check` | Prettier --check                      |

## Env-змінні

| Змінна                | Де читається        | Навіщо                                                                     |
| --------------------- | ------------------- | -------------------------------------------------------------------------- |
| `NEXT_PUBLIC_API_URL` | браузер             | Публічний URL API. Вшивається в бандл на етапі збірки                      |
| `API_INTERNAL_URL`    | сервер (RSC, дії)   | URL API усередині docker-мережі (напр. `http://api:8000`)                  |
| `OPENAPI_URL`         | `pnpm generate:api` | Звідки читати схему; за замовчуванням `http://localhost:8000/openapi.json` |

## Структура

```
src/
  app/
    (auth)/         # /login, /register — тільки для неавторизованих
    (app)/          # захищена частина: шапка, /filters, /filters/new, /filters/[id]
    api/auth/       # Route Handler-и логіну, реєстрації та виходу
  components/
    ui/             # згенеровані shadcn/ui компоненти — руками краще не правити
    form/           # поля, під'єднані до react-hook-form
    auth/, filters/ # форми й екрани конкретних розділів
  lib/
    api/            # згенерована схема + клієнт + розбір помилок
    auth/           # куки, сесія, оновлення токена
    filters/        # Server Actions, читання, мапінг params ↔ форма
    validation/     # zod-схеми форм (українські повідомлення)
  middleware.ts     # воротар маршрутів
```

Додати компонент shadcn/ui: `pnpm exec shadcn add <name>`.

## Відоме обмеження: категорії й регіони

Категорія, область і місто у формі фільтра — це числові ідентифікатори OLX, а
не випадні списки. Так вирішено свідомо, за результатами розвідки внутрішнього
API OLX (`docs/olx-api/README.md`):

- окремого JSON-ендпоінта з деревом категорій **немає** — воно вшите в HTML
  сторінки пошуку;
- довідник регіонів є (`/api/v1/geo-encoder/regions/`), але з браузера
  недосяжний: заважає і CORS, і WAF OLX, який ріже запити по HTTP/2-фінгерпринту.

Захардкоджений список категорій мовчки розійшовся б із реальністю, тож поки що
чесне числове поле з підказкою. Щоб з'явилися нормальні списки з пошуком,
бекенду потрібні власні довідникові ендпоінти-проксі.
