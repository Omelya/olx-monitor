import { redirect } from "next/navigation";

import { FILTERS_ROUTE } from "@/lib/routes";

/**
 * Власного змісту в корені немає: неавторизованого сюди й не пустить
 * middleware (відправить на `/login`), а авторизованому потрібен список
 * фільтрів.
 */
export default function HomePage() {
  redirect(FILTERS_ROUTE);
}
