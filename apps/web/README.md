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

## Скрипти

| Команда             | Що робить                        |
| ------------------- | -------------------------------- |
| `pnpm dev`          | dev-сервер із hot reload         |
| `pnpm build`        | production-збірка (`standalone`) |
| `pnpm start`        | запуск production-збірки         |
| `pnpm lint`         | ESLint                           |
| `pnpm typecheck`    | `tsc --noEmit`                   |
| `pnpm format`       | Prettier --write                 |
| `pnpm format:check` | Prettier --check                 |

## Env-змінні

| Змінна                | Де читається | Навіщо                                                              |
| --------------------- | ------------ | ------------------------------------------------------------------- |
| `NEXT_PUBLIC_API_URL` | браузер      | URL API для клієнтських запитів. Вшивається в бандл на етапі збірки |
| `API_INTERNAL_URL`    | сервер (RSC) | URL API усередині docker-мережі (напр. `http://api:8000`)           |

Логіка вибору — в [`src/lib/api.ts`](src/lib/api.ts).

## Структура

```
src/
  app/            # App Router: layout, головна сторінка
  components/
    ui/           # згенеровані shadcn/ui компоненти — руками краще не правити
    health-card.tsx, refresh-button.tsx
  lib/api.ts      # клієнт до backend-API
```

Додати компонент shadcn/ui: `pnpm dlx shadcn@latest add <name>`.
