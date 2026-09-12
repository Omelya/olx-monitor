"""Спільні залежності HTTP-шару.

Тут же живе `get_current_user` — єдина точка, де токен перетворюється на
користувача. Будь-який захищений маршрут просто просить `CurrentUser`, і на
невалідному, простроченому чи відкликаному токені отримує 401 ще до входу в
тіло функції.

Поруч — `VerifiedUser`: той самий користувач, але з підтвердженою поштою
акаунта. Його просять маршрути, які щось **створюють**; решта лишається на
`CurrentUser` (див. `get_verified_user`).

Вище за них — два гейти ролей, обидва поверх `VerifiedUser`: `ModeratorUser`
(пускає `moderator` і `superadmin`) і `SuperadminUser` (лише `superadmin`).
Обидва відмовляють **однаково** — тим самим `403 admin_required`, який не
називає ні потрібної ролі, ні наявної; чому саме так, у докстрінгу
`get_moderator_user`.

🔴 Обидва гейти ролей вимагають ще й **увімкненої 2FA** (`_require_admin_mfa`):
роль сама по собі перепусткою більше не є. Відмова тут — єдине місце в
проєкті, де код помилки інформативний (`admin_mfa_required` замість
`admin_required`), і це безпечно рівно тому, що бачить його лише той, хто вже
є адміністратором; докладно — у докстрінгах `_require_admin_mfa` і
`AdminMfaRequiredError`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.errors import AdminMfaRequiredError, AdminRequiredError, AuthenticationError
from app.core.rate_limit import (
    TELEGRAM_LINK_PER_IP,
    TELEGRAM_LINK_PER_USER,
    WATCH_CREATE_PER_IP,
    WATCH_CREATE_PER_USER,
    RateLimiter,
    client_ip,
    get_rate_limiter,
)
from app.core.redis import get_redis
from app.core.security import InvalidTokenError, TokenPayload, TokenType, decode_token
from app.core.token_store import TokenDenylist, get_token_denylist
from app.mail import MailNotConfiguredError, MailTransport
from app.mail import build_transport as build_mail_transport
from app.models import User
from app.models.user import MODERATOR_ROLES, SUPERADMIN_ROLES
from app.olx import OlxClient
from app.services import (
    AuthService,
    ChannelService,
    DictionaryService,
    FilterListingService,
    FilterService,
    NotificationService,
    PriceBenchmarkService,
    VehicleReportService,
    WatchService,
)
from app.services.auth import EmailNotVerifiedError
from app.services.channels import WebPushUnavailableError
from app.services.filter_values import FilterValueValidator
from app.services.mfa import MfaService
from app.telegram import TelegramNotConfiguredError, TelegramTransport, open_transport
from app.webhook import WebhookTransport
from app.webhook import build_transport as build_webhook_transport
from app.webpush import WebPushConfigError, WebPushNotConfiguredError, WebPushTransport
from app.webpush import build_transport as build_webpush_transport

#: `auto_error=False` — щоб на відсутній заголовок відповідав наш конверт
#: помилки, а не голий `{"detail": "Not authenticated"}` від Starlette.
bearer_scheme = HTTPBearer(
    scheme_name="bearer",
    description="JWT з `POST /auth/login` у заголовку `Authorization: Bearer <access_token>`",
    auto_error=False,
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
DenylistDep = Annotated[TokenDenylist, Depends(get_token_denylist)]
RedisDep = Annotated[Redis, Depends(get_redis)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
CredentialsDep = Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)]


def get_auth_service(session: SessionDep, denylist: DenylistDep) -> AuthService:
    return AuthService(session, denylist)


def get_filter_service(session: SessionDep) -> FilterService:
    return FilterService(session)


def get_price_benchmark_service(session: SessionDep) -> PriceBenchmarkService:
    return PriceBenchmarkService(session)


def get_vehicle_report_service(session: SessionDep) -> VehicleReportService:
    return VehicleReportService(session)


def get_filter_listing_service(session: SessionDep) -> FilterListingService:
    return FilterListingService(session)


def get_channel_service(session: SessionDep) -> ChannelService:
    return ChannelService(session)


def get_mfa_service(session: SessionDep) -> MfaService:
    return MfaService(session)


def get_notification_service(session: SessionDep) -> NotificationService:
    return NotificationService(session)


async def get_watch_service(session: SessionDep) -> AsyncIterator[WatchService]:
    """Стеження. Єдиний сервіс HTTP-шару з власним клієнтом до OLX.

    Клієнт живе рівно на час запиту й закривається разом з ним — так само, як
    транспорт Telegram вище. Обійтися без нього не вийде: `POST /watches`
    зобов'язаний з'ясувати, чи оголошення взагалі існує, бо `listing_id` у
    `listing_watches` — NOT NULL.

    ⚠️ **Слот `OlxRequestSlot` тут навмисно НЕ береться** — і це рішення, а не
    недогляд. Слот обмежує сумарний фоновий трафік воркера (опитування
    фільтрів + трекінг), де «зачекати до наступного проходу» нічого не коштує.
    Тут же на іншому кінці **чекає жива людина**, яка щойно вставила
    посилання: поставити її в чергу за пачкою фонових запитів означало б
    віддати таймаут замість стеження. Обсяг цього трафіку обмежений з іншого
    боку — обмеженням частоти (`limit_watch_create`) і лімітом стежень на
    користувача, тобто одним запитом на свідому дію людини, а не проходом по
    сотнях рядків.

    Створюється **на кожен запит до `/watches/*`**, включно з читанням, де OLX
    не потрібен: клієнт — це лише `httpx.AsyncClient` без з'єднань до першого
    запиту, тож ціна порожнього створення менша за ціну другої залежності й
    розгалуження по маршрутах.
    """
    async with OlxClient() as olx:
        yield WatchService(session, olx)


def get_dictionary_service(redis: RedisDep) -> DictionaryService:
    """Довідники OLX. БД тут не потрібна: усе живе в кеші, OLX і снімку."""
    return DictionaryService(redis)


async def get_telegram_transport() -> AsyncIterator[TelegramTransport | None]:
    """Клієнт Telegram на один запит; сесія закривається після відповіді.

    Без токена — `None`, а не виняток. Залежності FastAPI обчислюються **до**
    входу в тіло маршруту, тобто до того, як стало відомо, про який канал
    ідеться, і падати 503-ю на перевірці поштового каналу лише тому, що на
    сервері немає бота, було б абсурдом. 503 з машиночитним кодом віддає той,
    кому транспорт справді знадобився (`ChannelService.send_test`).
    """
    try:
        async with open_transport() as transport:
            yield transport
    except TelegramNotConfiguredError:
        yield None


def get_mail_transport() -> MailTransport | None:
    """SMTP-транспорт на один запит. Без `SMTP_HOST` — `None`, як і в Telegram."""
    try:
        return build_mail_transport()
    except MailNotConfiguredError:
        return None


def get_webpush_transport() -> WebPushTransport | None:
    """Транспорт web-push на один запит. Без VAPID-ключів — `None`.

    Зіпсовані ключі (половина пари від іншого ключа, не той розмір) — це вже
    не «функції немає», а помилка розгортання, і мовчати про неї не можна:
    503 з текстом кращий за канал, який тихо не працює.
    """
    try:
        return build_webpush_transport()
    except WebPushNotConfiguredError:
        return None
    except WebPushConfigError as exc:
        raise WebPushUnavailableError(str(exc)) from exc


def get_webhook_transport() -> WebhookTransport | None:
    """Транспорт вебхука на один запит. Вимкнені вебхуки — `None`.

    Перевіряти більше нічого: своїх креденшелів у вебхука немає, а адресу й
    секрет приносить користувач. Тому й гілки «зіпсована конфігурація», яка є
    в push, тут не існує.
    """
    if not settings.webhook_configured:
        return None
    return build_webhook_transport()


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
MfaServiceDep = Annotated[MfaService, Depends(get_mfa_service)]
FilterServiceDep = Annotated[FilterService, Depends(get_filter_service)]
FilterListingServiceDep = Annotated[FilterListingService, Depends(get_filter_listing_service)]
ChannelServiceDep = Annotated[ChannelService, Depends(get_channel_service)]
NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
DictionaryServiceDep = Annotated[DictionaryService, Depends(get_dictionary_service)]
WatchServiceDep = Annotated[WatchService, Depends(get_watch_service)]
PriceBenchmarkServiceDep = Annotated[PriceBenchmarkService, Depends(get_price_benchmark_service)]
VehicleReportServiceDep = Annotated[VehicleReportService, Depends(get_vehicle_report_service)]


def get_filter_value_validator(dictionaries: DictionaryServiceDep) -> FilterValueValidator:
    """Звірка значень `filter_enum_*` з довідником категорії.

    Через `DictionaryService`, а не через власний похід в OLX: опис категорії
    майже завжди вже лежить у Redis (форма щойно його показала), тож збереження
    фільтра в чужий сервіс не ходить. А коли довідника немає зовсім — валідатор
    мовчки пропускає перевірку (fail-open, див. `app/services/filter_values.py`).
    """
    return FilterValueValidator(dictionaries)


FilterValueValidatorDep = Annotated[FilterValueValidator, Depends(get_filter_value_validator)]
TelegramDep = Annotated[TelegramTransport | None, Depends(get_telegram_transport)]
MailDep = Annotated[MailTransport | None, Depends(get_mail_transport)]
WebPushDep = Annotated[WebPushTransport | None, Depends(get_webpush_transport)]
WebhookDep = Annotated[WebhookTransport | None, Depends(get_webhook_transport)]


def _extract_token(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Потрібен заголовок Authorization: Bearer <token>")
    return credentials.credentials


async def get_current_user(credentials: CredentialsDep, auth: AuthServiceDep) -> User:
    """Користувач із access-токена. 401 на будь-якій проблемі з токеном."""
    return await auth.resolve_access_token(_extract_token(credentials))


def get_access_token_payload(credentials: CredentialsDep) -> TokenPayload:
    """Розібраний access-токен поточного запиту — потрібен logout-у, щоб його погасити."""
    try:
        return decode_token(_extract_token(credentials), expected_type=TokenType.ACCESS)
    except InvalidTokenError as exc:
        raise AuthenticationError("Токен недійсний або прострочений") from exc


CurrentUser = Annotated[User, Depends(get_current_user)]
AccessTokenPayload = Annotated[TokenPayload, Depends(get_access_token_payload)]


async def get_verified_user(user: CurrentUser) -> User:
    """Те саме, що `CurrentUser`, але з підтвердженою поштою акаунта.

    Гейт **на створення**: `POST /filters` і всі `POST /channels/*`. Поки
    людина не довела, що скринька її, нових фільтрів і каналів у кабінеті не
    з'являється — інакше акаунт на чужу адресу живе повноцінним життям, а листи
    про нього летять тому, хто нічого не робив.

    ⚠️ **Тільки створення.** Читання, редагування, вимикання й видалення
    навмисно лишаються за `CurrentUser`: людина має могти почистити за собою й
    без підтвердження. Воркер і доставка гейту не бачать взагалі — уже створені
    фільтри працюють далі, гейт про нове, а не про зупинку наявного.

    Про 403 замість 404 (наскрізне правило проєкту тут не застосовне) — у
    докстрінгу `EmailNotVerifiedError`.

    `CurrentUser` вирішується один раз: FastAPI кешує залежності в межах запиту.
    """
    if not user.is_email_verified:
        raise EmailNotVerifiedError
    return user


VerifiedUser = Annotated[User, Depends(get_verified_user)]


async def _require_admin_mfa(user: User, mfa: MfaService) -> None:
    """Гейт другого фактора для адмінських маршрутів. Спільний для обох ролей.

    🔴 **Вимога власника: адмін без 2FA не має доступу до адмінських
    ендпоінтів узагалі.** Роль сама по собі більше не є перепусткою — і це не
    надмірність: адмінський токен відкриває чужі дані й незворотні дії, тобто
    ціна викраденого пароля адміністратора незрівнянна з ціною викраденого
    пароля користувача. Другий фактор — рівно те, що робить її знову
    порівнянною.

    ⚠️ **Порядок перевірок і чому він саме такий.** Спершу пошта
    (`VerifiedUser`), потім роль, і аж тоді 2FA. Наслідок навмисний: код
    `admin_mfa_required` бачить **лише той, хто вже є адміністратором**, —
    тобто окремий (тобто інформативний) код відмови не стає оракулом для
    стороннього. Той упирається в `admin_required` і не дізнається ні про
    існування цього коду, ні про те, що адмінські ролі взагалі є. Докладно —
    у докстрінгу `AdminMfaRequiredError`, це єдиний виняток із правила
    неінформативної відмови в усьому проєкті.

    ⚠️ **Курка й яйце розв'язана не тут, а в маршрутах `/me/mfa/*`**: вони
    стоять поверх звичайного `VerifiedUser` і за цим гейтом НЕ ховаються, тож
    наявний суперадмін, який після цієї зміни втратив адмінку, завжди може
    підключити собі 2FA й повернутися. Аварійний вихід на випадок, коли й це
    не спрацювало, лишається тим самим — `scripts/grant_role.py` на сервері.

    Ціна — один додатковий `SELECT` у `user_totp` на адмінський запит.
    Адмінських запитів у сервісі одиниці на день, і платити рядок за
    обов'язковість другого фактора тут явно варто.
    """
    if not await mfa.is_enabled(user):
        raise AdminMfaRequiredError


async def get_moderator_user(user: VerifiedUser, mfa: MfaServiceDep) -> User:
    """Модератор або суперадмін: роль, підтверджена пошта **і** увімкнена 2FA.

    🔴 Будується поверх `VerifiedUser`, а не поверх `CurrentUser`, і це не
    економія рядка. Адміністратор із непідтвердженою поштою — це одне з двох:
    або незавершена реєстрація (людина ще не довела, що скринька її), або
    чужий вхід у чужий акаунт. У першому випадку права видавати рано, у
    другому — не тому. Ціна помилки тут інша, ніж у гейта на створення:
    невідновлюваний доступ до чужої скриньки — єдине, що стоїть між зловмисником
    і відновленням пароля, тож саме адмінські маршрути мають вимагати
    підтвердження найсуворіше, а не найм'якше. Незручність нульова: людина, яка
    доросла до адмінських прав, точно може підтвердити свою пошту.

    Порядок відмов із цього випливає: непідтверджена пошта дає `403
    email_not_verified` (від `get_verified_user`) ще до того, як роль взагалі
    читається, — тобто адміністратор без підтвердження всередину не проходить.

    🔴 **Перевірка — належність до переліку, а не порівняння ролей.** Роль
    зберігається рядком, а `Role` — `StrEnum`, тобто будь-яке `>=` порівнювало
    б значення **лексикографічно**, і `"user" > "superadmin"` виявилося б
    правдою. Таке підвищення прав було б абсолютно тихим, тому ієрархія
    записана явними множинами (`MODERATOR_ROLES`, `SUPERADMIN_ROLES` у
    `app/models/user.py`), а не порядком.

    ⚠️ **Невідоме значення в колонці не дає нічого — fail-closed**, і це
    протилежно до сусідньої полиці, де невідома назва fail-**open** віддає
    `paid` (`PlanLimits.resolve()`). Різниця в ціні помилки: зіпсована полиця
    коштує людині кількох фільтрів, зіпсована роль коштувала б сервісу —
    рядок-одрук у базі не має відкривати адмінку. Перевірка «чи є роль у
    переліку дозволених» дає це задарма: усе, чого немає в `Role`, не є і в
    множині.

    Не той рівень — `403 admin_required` з навмисно беззмістовним текстом: він
    не розрізняє «ти не адміністратор», «ти лише модератор» і «такого
    користувача немає». Докладно — у докстрінгу `AdminRequiredError`.

    🔴 **Третя перевірка — увімкнена 2FA** (`_require_admin_mfa`), і вона
    остання навмисно: її окремий код відмови має діставатися лише тому, хто
    вже пройшов дві попередні, тобто вже є адміністратором. Див. там же.

    `VerifiedUser` вирішується один раз: FastAPI кешує залежності в межах запиту.
    """
    if user.role not in MODERATOR_ROLES:
        raise AdminRequiredError
    await _require_admin_mfa(user, mfa)
    return user


async def get_superadmin_user(user: VerifiedUser, mfa: MfaServiceDep) -> User:
    """Суперадмін і більше ніхто: роль, підтверджена пошта **і** увімкнена 2FA.

    Усе, що написано в `get_moderator_user` про `VerifiedUser`, про
    перевірку переліком, про fail-closed і про гейт 2FA, стосується й цієї
    залежності — вони відрізняються рівно однією множиною.

    🔴 **Відмова модераторові байт у байт така сама, як відмова звичайному
    користувачеві**, і це вимога, а не збіг. Якби текст відмови відрізнявся
    («потрібні права суперадміна» проти «потрібні права адміністратора»),
    будь-хто міг би за різницею відповідей з'ясувати **власний** рівень
    доступу, а на маршруті, що приймає чужий `user_id`, — і чужий. Тому код,
    статус і тіло тут ті самі, що в модераторському гейті, до останнього
    символу; тримає це тест
    (`tests/test_roles.py::test_refusal_is_identical_for_moderator_and_plain_user`).

    `VerifiedUser` вирішується один раз: FastAPI кешує залежності в межах запиту.
    """
    if user.role not in SUPERADMIN_ROLES:
        raise AdminRequiredError
    await _require_admin_mfa(user, mfa)
    return user


#: Публічні аліаси поруч із `CurrentUser` і `VerifiedUser` — маршрут просить
#: потрібний рівень і далі не думає про перевірку взагалі.
ModeratorUser = Annotated[User, Depends(get_moderator_user)]
SuperadminUser = Annotated[User, Depends(get_superadmin_user)]

#: 🪦 Аліас до `SuperadminUser`, лишений заради наявних маршрутів.
#:
#: **Аліас, а не окрема залежність, і не перейменування викликів.** Обидві
#: альтернативи гірші: власна копія перевірки — це другий гейт, який колись
#: розійдеться з першим, а масове перейменування `AdminUser` → `SuperadminUser`
#: по маршрутах роздуло б цю задачу дифом, який нічого не міняє по суті.
#: Аліас же робить твердження, яке тут і треба зафіксувати: **колишній
#: «адміністратор» — це рівно сьогоднішній суперадмін**, той самий набір
#: людей і до, і після міграції.
#:
#: Нові маршрути просять `SuperadminUser` або `ModeratorUser` за іменем; цей
#: аліас — сумісність, а не третій рівень доступу.
AdminUser = SuperadminUser


async def limit_telegram_link(request: Request, user: CurrentUser, limiter: RateLimiterDep) -> None:
    """Обмеження на видачу кодів прив'язки — залежність, а не код у маршруті.

    Тут, на відміну від `/auth/*`, обидва виміри відомі ще до тіла запиту
    (користувач із токена й адреса з'єднання), тож перевірка лягає в залежність
    і не засмічує сам маршрут. `CurrentUser` вирішується один раз: FastAPI
    кешує залежності в межах запиту.
    """
    await limiter.guard(
        (TELEGRAM_LINK_PER_USER, str(user.id)),
        (TELEGRAM_LINK_PER_IP, client_ip(request)),
    )


async def _limit_watch_create(request: Request, user: CurrentUser, limiter: RateLimiterDep) -> None:
    """Обмеження на створення стежень — залежність, за зразком link-token.

    ⚠️ Причина тут інша, ніж у решти лімітів проєкту. Ті стережуть перебір
    пароля або наш власний ресурс; `POST /watches` **ходить у чужий API**, і
    без цієї межі він був би готовим способом ганяти OLX нашими руками — з
    будь-якого підтвердженого акаунта, скільки завгодно разів. Виміри парні,
    як і скрізь: користувач із токена й адреса з'єднання.

    Ліміт лічить **спроби**, а не створені стеження, і це навмисно: у OLX ми
    йдемо ще до того, як стало відомо, чи оголошення існує, тож невдала спроба
    коштує чужому API рівно стільки ж, скільки вдала.
    """
    await limiter.guard(
        (WATCH_CREATE_PER_USER, str(user.id)),
        (WATCH_CREATE_PER_IP, client_ip(request)),
    )


#: Готова до підстановки в `dependencies=[...]` маршруту — щоб у самому
#: маршруті не з'являвся другий імпорт `Depends` заради одного рядка.
limit_watch_create = Depends(_limit_watch_create)
