import type { NextResponse } from "next/server";

import { apiMutate } from "@/lib/api/server";
import type { RegionRead } from "@/lib/api/types";
import type { DictionaryResult } from "@/lib/dictionaries/contract";
import { dictionaryResponse } from "@/lib/dictionaries/server";

/** `GET /api/dictionaries/regions` — 25 областей для першого кроку каскаду. */
export async function GET(): Promise<NextResponse<DictionaryResult<RegionRead>>> {
  return dictionaryResponse(await apiMutate((client) => client.GET("/dictionaries/regions")));
}
