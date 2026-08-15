import "server-only";

import { apiQuery, type ApiResult } from "@/lib/api/server";
import type { FilterRead } from "@/lib/api/types";

/** Читання фільтрів для рендеру сторінок. Мутації — в `actions.ts`. */

export function listFilters(): Promise<ApiResult<FilterRead[]>> {
  return apiQuery((client) => client.GET("/filters"));
}

export function getFilter(filterId: number): Promise<ApiResult<FilterRead>> {
  return apiQuery((client) =>
    client.GET("/filters/{filter_id}", { params: { path: { filter_id: filterId } } }),
  );
}
