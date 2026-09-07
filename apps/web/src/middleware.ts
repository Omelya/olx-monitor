import { NextResponse, type NextRequest } from "next/server";

import { requestTokenRefresh } from "@/lib/auth/refresh";
import {
  ACCESS_TOKEN_COOKIE,
  REFRESH_TOKEN_COOKIE,
  clearedTokenCookies,
  isTokenUsable,
  tokenCookies,
  type TokenCookie,
} from "@/lib/auth/tokens";
import {
  DEFAULT_AUTHED_ROUTE,
  GUEST_ROUTES,
  LOGIN_ROUTE,
  PUBLIC_ROUTES,
  SESSION_ENDED_REASONS,
  safeNextPath,
} from "@/lib/routes";

/**
 * Воротар маршрутів і проактивне оновлення токена.
 *
 * 1. Неавторизованого із захищеного маршруту відправляє на `/login`
 *    (із `?next=`, щоб після входу повернути туди, куди він ішов).
 * 2. Авторизованого з `/login` і `/register` — на `/filters`.
 * 3. Якщо access-токен протух, а refresh ще живий — тихо міняє пару тут, до
 *    рендеру сторінки. Під час рендеру RSC куки писати не можна, тому це
 *    єдине місце, де оновлення непомітне для користувача.
 *
 * Оновлення навмисно **не** робиться на префетчах Next.js: бекенд ротує
 * refresh-токени (старий гасне після обміну), а префетчі летять пачками —
 * паралельні обміни одним токеном вибили б користувача із сесії.
 *
 * 🔴 **`/admin` цей файл стереже рівно так само, як решту застосунку, — і не
 * більше.** Ніякої окремої гілки під адмінку тут немає навмисно, бо додати її
 * було б нічим: усе, що видно middleware, — це куки, тобто відповідь на «чи
 * авторизований», яку `/admin` уже отримує від пункту 1 (матчер виключає лише
 * `/api/*` і статику, тож адмінські адреси проходять через нього як усі інші).
 * Питання «а чи це адмін» тут відповісти **неможливо чесно**: роль живе на
 * сервері, у куці її немає, і обидва способи її сюди принести — погані. Класти
 * роль у куку означає дозволити клієнтові редагувати власні права; читати тіло
 * JWT — повірити тому, що роль не змінилася відтоді, як токен видали, хоча її
 * могли зняти хвилину тому. Тому справжня перевірка ролі стоїть на сервері, у
 * `(admin)/layout.tsx`, де `readMe()` питає API і отримує свіжу відповідь.
 * Поділ навмисний: тут — дешевий відсів неавторизованих, там — межа доступу.
 *
 * ⚠️ Пункт 2 має виняток, без якого застосунок зациклюється. `isTokenUsable`
 * перевіряє лише підпис і строк — тобто те, що видно з куки. Бекенд може
 * відкинути цілком «придатний» токен з причин, яких тут не видно: акаунт
 * видалено (`account_deleted`) чи деактивовано, токен відкликано виходом з
 * іншого пристрою. Тоді рендер сторінки отримує 401 і веде людину на
 * `/login?reason=expired` — а пункт 2, побачивши ту саму «придатну» куку,
 * повертає її назад у застосунок, і все починається спочатку. Браузер
 * здається на `ERR_TOO_MANY_REDIRECTS`, і замість форми входу людина бачить
 * помилку мережі. Тому `?reason=` на гостьовому маршруті обробляється до
 * всього іншого: форму показуємо, а мертві куки стираємо (див.
 * `SESSION_ENDED_REASONS`).
 */

function isPrefetch(request: NextRequest): boolean {
  return (
    request.headers.get("next-router-prefetch") === "1" ||
    request.headers.get("purpose") === "prefetch"
  );
}

function matches(pathname: string, routes: readonly string[]): boolean {
  return routes.some((route) => pathname === route || pathname.startsWith(`${route}/`));
}

function isGuestRoute(pathname: string): boolean {
  return matches(pathname, GUEST_ROUTES);
}

/** Чи привів людину сюди сам застосунок, бо токени перестали працювати. */
function isSessionEnded(request: NextRequest): boolean {
  const reason = request.nextUrl.searchParams.get("reason");
  return SESSION_ENDED_REASONS.some((value) => value === reason);
}

function applyCookies(response: NextResponse, cookies: readonly TokenCookie[]): NextResponse {
  for (const cookie of cookies) {
    response.cookies.set(cookie.name, cookie.value, cookie.options);
  }
  return response;
}

export async function middleware(request: NextRequest): Promise<NextResponse> {
  const { pathname, search } = request.nextUrl;

  // Сторінки за посиланнями з листів — до будь-яких перевірок сесії: обмін
  // одноразового коду на дію не має залежати від того, залогінений браузер
  // чи ні, а зайвий обмін refresh-токена тут коштував би людині сесії.
  if (matches(pathname, PUBLIC_ROUTES)) {
    return NextResponse.next();
  }

  const guestRoute = isGuestRoute(pathname);

  // «Сесія закінчилася» — це не здогад, а факт від того, хто щойно отримав
  // 401 (або сам видалив акаунт). Куку, яка локально виглядає придатною,
  // стираємо тут: інакше наступна навігація знову повірить їй і піде по колу.
  if (guestRoute && isSessionEnded(request)) {
    return applyCookies(NextResponse.next({ request }), clearedTokenCookies());
  }

  const accessToken = request.cookies.get(ACCESS_TOKEN_COOKIE)?.value;
  const refreshToken = request.cookies.get(REFRESH_TOKEN_COOKIE)?.value;

  let authenticated = isTokenUsable(accessToken);
  let renewed: TokenCookie[] | null = null;
  let sessionRejected = false;

  if (!authenticated && refreshToken) {
    if (isPrefetch(request)) {
      // Не витрачаємо одноразовий refresh на префетч — справжня навігація
      // оновить пару сама.
      return NextResponse.next();
    }
    const outcome = await requestTokenRefresh(refreshToken);
    if (outcome.status === "renewed") {
      renewed = [...tokenCookies(outcome.tokens)];
      request.cookies.set(ACCESS_TOKEN_COOKIE, outcome.tokens.access_token);
      request.cookies.set(REFRESH_TOKEN_COOKIE, outcome.tokens.refresh_token);
      authenticated = true;
    } else if (outcome.status === "rejected") {
      sessionRejected = true;
    }
  }

  if (!authenticated && !guestRoute) {
    const target = request.nextUrl.clone();
    target.pathname = LOGIN_ROUTE;
    target.search = "";
    const from = safeNextPath(`${pathname}${search}`);
    if (from) {
      target.searchParams.set("next", from);
    }
    if (sessionRejected || refreshToken) {
      target.searchParams.set("reason", "expired");
    }
    const response = NextResponse.redirect(target);
    // Мертві куки стираємо, щоб на кожній наступній сторінці не ходити
    // по новий токен даремно.
    return sessionRejected ? applyCookies(response, clearedTokenCookies()) : response;
  }

  if (authenticated && guestRoute) {
    const next = safeNextPath(request.nextUrl.searchParams.get("next")) ?? DEFAULT_AUTHED_ROUTE;
    const target = new URL(next, request.nextUrl);
    return applyCookies(NextResponse.redirect(target), renewed ?? []);
  }

  // `{ request }` обов'язковий: інакше сторінка відрендериться зі старою,
  // уже протухлою кукою, і апікол усередині RSC отримає 401.
  return applyCookies(NextResponse.next({ request }), renewed ?? []);
}

export const config = {
  matcher: [
    /*
     * Усе, крім:
     *  - `/api/*` — власні Route Handler-и (вхід/вихід мають працювати без сесії);
     *  - службової статики Next.js та файлів із розширенням.
     */
    "/((?!api/|_next/static|_next/image|favicon.ico|.*\\.[\\w]+$).*)",
  ],
};
