import type { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import type { CityRead } from "@/lib/api/types";
import type { DictionaryResult } from "@/lib/dictionaries/contract";
import { badRequest, dictionaryResponse, pathId } from "@/lib/dictionaries/server";

/** `GET /api/dictionaries/regions/{regionId}/cities` — другий крок каскаду. */
export async function GET(
  _request: Request,
  { params }: { params: Promise<{ regionId: string }> },
): Promise<NextResponse<DictionaryResult<CityRead>>> {
  const regionId = pathId((await params).regionId);
  if (regionId === null) {
    return badRequest();
  }
  return dictionaryResponse(
    await apiMutate((client) =>
      client.GET("/dictionaries/regions/{region_id}/cities", {
        params: { path: { region_id: regionId } },
      }),
    ),
  );
}
