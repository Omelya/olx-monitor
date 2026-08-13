/**
 * Зручні псевдоніми до типів зі згенерованої схеми.
 *
 * `schema.d.ts` руками не правиться — він перегенеровується з `/openapi.json`
 * (`pnpm generate:api`). Цей файл лише дає коротші імена, щоб решта коду не
 * писала `components["schemas"]["FilterRead"]` у кожному рядку.
 */

import type { components } from "./schema";

export type FilterRead = components["schemas"]["FilterRead"];
export type FilterCreate = components["schemas"]["FilterCreate"];
export type FilterUpdate = components["schemas"]["FilterUpdate"];
export type FilterParams = components["schemas"]["FilterParams"];
export type Currency = components["schemas"]["Currency"];
export type ItemState = components["schemas"]["ItemState"];
export type OwnerType = components["schemas"]["OwnerType"];
export type SortBy = components["schemas"]["SortBy"];
export type NotificationChannelRead = components["schemas"]["NotificationChannelRead"];
export type TelegramLinkRead = components["schemas"]["TelegramLinkRead"];
export type TokenPair = components["schemas"]["TokenPair"];
export type UserRead = components["schemas"]["UserRead"];
export type ErrorResponse = components["schemas"]["ErrorResponse"];
export type ErrorDetail = components["schemas"]["ErrorDetail"];
