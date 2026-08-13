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
    api/dictionaries/ # Route Handler-и довідників OLX (проксі до бекенду)
  components/
    ui/             # згенеровані shadcn/ui компоненти — руками краще не правити
    form/           # поля, під'єднані до react-hook-form
    auth/, filters/ # форми й екрани конкретних розділів
  lib/
    api/            # згенерована схема + клієнт + розбір помилок
    auth/           # куки, сесія, оновлення токена
    dictionaries/   # довідники OLX: хук із кешем, побудова варіантів списку
    filters/        # Server Actions, читання, мапінг params ↔ форма
    validation/     # zod-схеми форм (українські повідомлення)
  middleware.ts     # воротар маршрутів
```

Додати компонент shadcn/ui: `pnpm exec shadcn add <name>`.

## Довідники у формі фільтра

Категорія та каскад «область → місто → район» — це комбобокси з пошуком
(`components/form/combobox-field.tsx`). Дані беруться не з OLX напряму:
браузеру туди зась (CORS + WAF, `docs/olx-api/README.md`, §2.1), тому ланцюг
такий:

```
браузер → /api/dictionaries/*  (Route Handler, читає httpOnly-куку)
        → /dictionaries/*      (наш API, Bearer-токен, кеш у Redis)
        → OLX
```

Route Handler потрібен саме тому, що токен лежить у httpOnly-куці: клієнтський
компонент не може додати `Authorization` сам. Відповіді кешуються в пам'яті
вкладки (`lib/dictionaries/client.ts`) — дерево категорій важить ~150 КБ, і
тягнути його на кожне відкриття форми немає сенсу.

Три речі, які варто знати, перш ніж це чіпати:

- **Довідник може не приїхати** (OLX за WAF, кеш порожній). Тоді на місці
  комбобокса з'являється поле для ручного введення id — інакше падіння
  довідника заблокувало б створення фільтрів узагалі. Це не гіпотетичний
  сценарій: снімка міст на бекенді немає.
- **Списки великі**: 1917 міст у Львівській області, 2202 категорії. Малюється
  максимум 100 збігів, решта — за пошуком.
- **Зміна області скидає місто й район.** Місто з іншої області дає фільтр,
  який мовчки нічого не знаходить.

⚠️ `lib/filters/params.ts` навмисно переносить параметри, яких у формі немає
(`state`, `owner_type`, `sort_by`, категорійні `filter_enum_*`), щоб `PUT` їх
не стирав. Додаючи поле у форму, треба додати його і в `EDITABLE_PARAM_KEYS`.
