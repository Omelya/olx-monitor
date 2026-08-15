import type { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import type { DistrictRead } from "@/lib/api/types";
import type { DictionaryResult } from "@/lib/dictionaries/contract";
import { badRequest, dictionaryResponse, pathId } from "@/lib/dictionaries/server";

/**
 * `GET /api/dictionaries/cities/{cityId}/districts` — третій крок каскаду.
 *
 * Порожній список тут — звичайна відповідь: райони має 13 міст із ~30 тисяч.
 */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ cityId: string }> },
): Promise<NextResponse<DictionaryResult<DistrictRead>>> {
  const cityId = pathId((await params).cityId);
  if (cityId === null) {
    return badRequest();
  }
  return dictionaryResponse(
    await apiMutate((client) =>
      client.GET("/dictionaries/cities/{city_id}/districts", {
        params: { path: { city_id: cityId } },
      }),
    ),
  );
}
