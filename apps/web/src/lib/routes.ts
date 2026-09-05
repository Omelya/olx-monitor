/** Маршрути застосунку в одному місці — щоб редіректи не розповзалися рядками. */

export const LOGIN_ROUTE = "/login";
export const REGISTER_ROUTE = "/register";
export const FILTERS_ROUTE = "/filters";
export const NEW_FILTER_ROUTE = "/filters/new";
export const WATCHES_ROUTE = "/watches";
export const CHANNELS_ROUTE = "/channels";
export const HISTORY_ROUTE = "/history";
export const SETTINGS_ROUTE = "/settings";
/**
 * Сітка тарифів. Публічна навмисно — рівно з тієї ж причини, що й `GET /plans`
 * у бекенді: прайс має бути видно **до** реєстрації, а не лише зсередини
 * кабінету. Тому маршрут ще й у `PUBLIC_ROUTES` нижче.
 */
export const PLANS_ROUTE = "/plans";
export const EMAIL_CONFIRM_ROUTE = "/email/confirm";
/** Підтвердження пошти **акаунта** — не плутати з `/email/confirm` (адреса сповіщень). */
export const EMAIL_VERIFY_ROUTE = "/email/verify";
export const EMAIL_UNSUBSCRIBE_ROUTE = "/email/unsubscribe";
export const OFFLINE_ROUTE = "/offline";

/** Куди йде авторизований користувач за замовчуванням. */
export const DEFAULT_AUTHED_ROUTE = FILTERS_ROUTE;

/** Маршрути тільки для неавторизованих: авторизованого звідси відкидає middleware. */
export const GUEST_ROUTES = [LOGIN_ROUTE, REGISTER_ROUTE] as const;

/**
 * Причини, з якими застосунок сам приводить людину на `/login`.
 *
 * Обидві означають одне: **токени в куках більше не працюють**, хоч і
 * виглядають придатними. `expired` ставить той, хто отримав 401 від бекенда
 * (middleware після відмови в оновленні, `apiQuery` під час рендеру, Server
 * Action), `deleted` — видалення власного акаунта.
 *
 * Перелік потрібен саме middleware: без нього авторизованого з `/login` він
 * відкидає назад у застосунок, і виходить цикл (див. його докстрінг).
 */
export const SESSION_ENDED_REASONS = ["expired", "deleted"] as const;

/**
 * Маршрути, відкриті **всім** — і гостю, і авторизованому.
 *
 * Це не те саме, що `GUEST_ROUTES`: звідти авторизованого відкидає на
 * `/filters`, а сюди він має потрапити так само, як гість. Тут живуть сторінки
 * за посиланнями з листів: людина відкриває лист у поштовому клієнті на
 * телефоні, де сесії немає, і єдиний доказ, хто вона, — код у посиланні.
 *
 * `/offline` тут із іншої причини, і вона не про людину: цю сторінку кладе
 * собі в кеш service worker під час установлення (`public/sw.js`), а
 * встановлюється він і до входу теж. Редірект на `/login` перетворив би
 * кешовану відповідь на `redirected`, а таку не можна віддати з
 * `respondWith()` на навігацію — офлайн-сторінка просто не показалася б.
 */
export const PUBLIC_ROUTES = [
  PLANS_ROUTE,
  EMAIL_CONFIRM_ROUTE,
  EMAIL_VERIFY_ROUTE,
  EMAIL_UNSUBSCRIBE_ROUTE,
  OFFLINE_ROUTE,
] as const;

/** Форма редагування фільтра. */
export function filterRoute(id: number): string {
  return `${FILTERS_ROUTE}/${id}`;
}

/**
 * Стрічка оголошень фільтра — усе, що він знайшов.
 *
 * Окремий сегмент під формою редагування, а не `?tab=`: це різні сторінки з
 * різними даними, і посилання на стрічку має пережити пересилання та «назад».
 * Клік на назву фільтра в списку веде саме сюди, а редагування лишилося за
 * олівцем — читають стрічку значно частіше, ніж правлять умову.
 */
export function filterListingsRoute(id: number): string {
  return `${FILTERS_ROUTE}/${id}/listings`;
}

/**
 * Повна історія одного оголошення — усе, що з ним відбувалося.
 *
 * Окремий маршрут, а не розкриття рядка на місці: історія оголошення — це
 * власна сторінка з власною адресою, яку можна переслати й покласти в
 * закладки. Розкриття на місці не пережило б ні перезавантаження, ні кнопку
 * «назад», а рядок списку показує лише **останню** зміну — решта подій живуть
 * саме тут.
 *
 * `id` — оголошення в **нашій** базі (`listing.id` з рядка історії), а не
 * `olx_id`: другий належить OLX і в наших маршрутах не значить нічого.
 */
export function historyListingRoute(id: number): string {
  return `${HISTORY_ROUTE}/${id}`;
}

/**
 * Конкретне стеження у списку.
 *
 * Окремої сторінки в стеження немає — усе, що з ним можна зробити, живе в
 * картці, — тому це якір у списку. Потрібен він рівно для однієї ситуації:
 * `watch_already_exists` віддає id наявного стеження в `details`, і замість
 * глухого кута «ви вже стежите за цим» людина отримує посилання, яке
 * прокручує список до потрібної картки.
 */
export function watchAnchor(id: number): string {
  return `${WATCHES_ROUTE}#watch-${id}`;
}

/** Id елемента картки — пара до `watchAnchor`, щоб якір і розмітка не розійшлися. */
export function watchElementId(id: number): string {
  return `watch-${id}`;
}

/**
 * Перевірка адреси з `?next=` перед редіректом.
 *
 * Пропускаємо тільки шлях у межах свого сайту. Без цієї перевірки
 * `?next=//evil.example` перетворився б на відкритий редірект: браузер
 * трактує `//host` як абсолютний URL.
 */
export function safeNextPath(value: string | null | undefined): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) {
    return null;
  }
  return value;
}
