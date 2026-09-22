"""Канали доставки: видача коду прив'язки, список, перевірка, від'єднання.

Правило те саме, що й у фільтрах (`app/services/filters.py`): **жоден метод не
приймає просто `channel_id`** — лише пару `(user_id, channel_id)`, і власник
входить у `WHERE`, а не перевіряється окремим `if` після вибірки. Чужий канал
дає 404, а не 403: 403 підтвердив би, що об'єкт існує.

Другу половину прив'язки завершують окремі модулі, бо в них немає жодного
`user_id`: єдиний доказ, хто ти, — одноразовий код. Для Telegram це
`app/services/telegram_link.py` (`/start <token>` боту), для пошти —
`app/services/email_link.py` (посилання в листі).

**Web-push другої половини не має взагалі.** Підписку створює сам браузер уже
всередині сесії, і доводити доступ ні до чого не треба: `endpoint` видав
push-сервіс тому браузеру, який його попросив. Тому канал `webpush`
з'являється одним запитом — і одразу активним.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import APIError, ConflictError, NotFoundError
from app.mail import (
    MailConfigError,
    MailError,
    MailNotConfiguredError,
    MailRejectedError,
    MailSender,
    MailTransport,
    build_confirmation_email,
    build_test_email,
    confirm_url,
    unsubscribe_url,
)
from app.models import (
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    EmailAddress,
    NotificationChannel,
    NotificationDelivery,
    TelegramAccount,
    User,
)
from app.models.user import DEFAULT_PLAN
from app.services.email_link import confirm_invitation
from app.services.plans import PlanLimits
from app.telegram import (
    TelegramAuthError,
    TelegramBlockedError,
    TelegramError,
    TelegramSender,
    TelegramTransport,
    build_test_message,
)
from app.webhook import (
    WebhookError,
    WebhookGoneError,
    WebhookRejectedError,
    WebhookTransport,
    WebhookUrlError,
    build_test_webhook,
    generate_secret,
    validate_url,
)
from app.webpush import (
    WebPushAuthError,
    WebPushConfigError,
    WebPushError,
    WebPushGoneError,
    WebPushNotConfiguredError,
    WebPushSender,
    WebPushTransport,
    build_test_push,
)

logger = logging.getLogger(__name__)

#: Довжина коду прив'язки в байтах ентропії. `token_urlsafe(24)` дає 32 символи
#: з алфавіту `[A-Za-z0-9_-]` — рівно те, що Telegram приймає в `?start=`
#: (до 64 символів, лише ці символи), і те, що влазить у `varchar(64)`.
_TOKEN_BYTES = 24

#: Як часто одному користувачу можна просити лист підтвердження. Без цієї
#: паузи авторизований користувач перетворив би сервіс на «надішли N листів на
#: будь-яку чужу адресу» простим циклом по формі.
_CONFIRMATION_MIN_INTERVAL = timedelta(seconds=60)


class ChannelNotFoundError(NotFoundError):
    """Каналу немає — або він чужий. Ззовні ці випадки нерозрізненні."""

    code = "channel_not_found"
    message = "Канал сповіщень не знайдено"


class TelegramUnavailableError(APIError):
    """Бот не налаштований на сервері — надсилати нічим.

    503, а не 500: це не поломка, а стан розгортання, і клієнт має право
    відрізнити «адмін не додав токен» від «щось зламалося».
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "telegram_not_configured"
    message = "Telegram-бот не налаштований на сервері"


class TelegramSendFailedError(APIError):
    """Telegram не прийняв повідомлення (мережа, 5xx, відхилений запит)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "telegram_send_failed"
    message = "Не вдалося надіслати повідомлення в Telegram"


class TelegramChannelBlockedError(ConflictError):
    """Користувач заблокував бота — канал щойно вимкнено."""

    code = "telegram_blocked"
    message = (
        "Бот заблокований у цьому чаті, тому канал вимкнено. "
        "Розблокуйте бота в Telegram і підключіть його заново."
    )


class EmailUnavailableError(APIError):
    """SMTP не налаштований на сервері — надсилати нічим.

    503, як і для бота без токена: це стан розгортання, а не поломка, і
    клієнт має право відрізнити «адмін не додав SMTP» від «щось зламалося».
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "email_not_configured"
    message = "Надсилання пошти не налаштоване на сервері"


class EmailSendFailedError(APIError):
    """SMTP не прийняв лист (мережа, 4xx, таймаут)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "email_send_failed"
    message = "Не вдалося надіслати лист"


class EmailChannelRejectedError(ConflictError):
    """Адресу відхилено остаточно — канал щойно вимкнено."""

    code = "email_rejected"
    message = (
        "Поштовий сервер остаточно відхилив цю адресу, тому канал вимкнено. "
        "Перевірте адресу й підключіть пошту заново."
    )


class EmailAlreadyConfirmedError(ConflictError):
    """Цю адресу користувач уже підтвердив — другого разу не треба."""

    code = "email_already_confirmed"
    message = "Ця адреса вже підтверджена й підключена"


class EmailConfirmationThrottledError(APIError):
    """Лист підтвердження щойно надсилали.

    429, а не 409: це саме «забагато запитів», і клієнт має право показати
    «зачекайте хвилину», а не «щось не так з адресою».
    """

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "email_confirmation_throttled"
    message = "Лист підтвердження вже надіслано. Перевірте пошту або спробуйте за хвилину."


class WebPushUnavailableError(APIError):
    """VAPID-ключі не налаштовані на сервері — підписуватися нема на що.

    503, як і бот без токена: це стан розгортання, а не поломка, і клієнт має
    право відрізнити «адмін не згенерував ключі» від «щось зламалося».
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "webpush_not_configured"
    message = "Push-сповіщення не налаштовані на сервері"


class WebPushSendFailedError(APIError):
    """Push-сервіс не прийняв повідомлення (мережа, 5xx, 400)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "webpush_send_failed"
    message = "Не вдалося надіслати push-сповіщення"


class WebPushSubscriptionGoneError(ConflictError):
    """Підписка протухла — канал щойно вимкнено.

    Найчастіший стан із усіх «каналів, що вимкнулися самі»: підписки
    протухають без жодної дії користувача, і сказати про це треба словами.
    """

    code = "webpush_subscription_gone"
    message = (
        "Ця підписка більше не діє, тому канал вимкнено. "
        "Дозвольте сповіщення в браузері й підпишіться заново."
    )


class WebPushSubscriptionInvalidError(APIError):
    """Браузер прислав підписку, яку неможливо використати.

    422, а не 400: тіло синтаксично коректне, але ключі в ньому не ті —
    не base64url або не тієї довжини.
    """

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "webpush_subscription_invalid"
    message = "Підписка браузера некоректна"


class WebhookUnavailableError(APIError):
    """Вихідні вебхуки вимкнені на цьому стенді (`WEBHOOK_ENABLED=false`)."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "webhook_not_configured"
    message = "Канал «вебхук» вимкнений на цьому сервері"


class WebhookPlanRequiredError(APIError):
    """Полиця користувача не дає каналу «вебхук».

    **403, а не 409** — на відміну від `ActiveFilterLimitError` поруч. Ліміт
    фільтрів — це конфлікт із поточним станом («вимкни якийсь інший, і
    вийде»), і 409 там читається правильно. Тут стан не конфліктує ні з чим:
    скільки каналів людина не видали, вебхук на `free` не з'явиться. Це те
    саме за формою, що й `EmailNotVerifiedError` (`app/services/auth.py`) —
    властивість **власного** акаунта, яка ні від кого не секрет і яку людина
    може змінити сама. 404 тут теж не підходить: маршрут існує, і ховати його
    означало б лишити людину без єдиної підказки, що робити далі.

    Текст називає полицю, а не звинувачує: людина нічого не зробила
    неправильно — вона просто ще не на тій полиці.
    """

    status_code = status.HTTP_403_FORBIDDEN
    code = "webhook_requires_paid_plan"
    message = (
        "Вебхук доступний на платному тарифі. На безкоштовному працюють "
        "Telegram, пошта й сповіщення в браузері."
    )


class WebhookSendFailedError(APIError):
    """Приймач не взяв перевірочний запит.

    502, а не 500: помилка сталася на тому кінці, і наш сервіс справний.
    Текст відповіді чужого сервера сюди **не** потрапляє — рівно з тієї ж
    причини, що й у пошти (`email_api_error`): він осідає в логах, а не в
    відповіді користувачу.
    """

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "webhook_send_failed"
    message = "Приймач вебхука не прийняв перевірочний запит"


class WebhookChannelRejectedError(ConflictError):
    """Приймач відповів 410 — канал щойно вимкнено."""

    code = "webhook_gone"
    message = (
        "Приймач відповів, що його більше немає (410), тому канал вимкнено. "
        "Створіть канал заново з чинною адресою."
    )


class EmailConfirmationNotFoundError(NotFoundError):
    """Коду підтвердження не існує — вигаданий або вже використаний."""

    code = "email_confirmation_not_found"
    message = "Посилання підтвердження недійсне або вже використане"


class EmailConfirmationExpiredError(ConflictError):
    """Код був, але його час минув."""

    code = "email_confirmation_expired"
    message = "Термін дії посилання минув. Замовте підтвердження ще раз."


@dataclass(frozen=True, slots=True)
class LastDelivery:
    """Остання спроба доставки в один канал — зріз `notification_deliveries`.

    Текст помилки сюди навмисно не їде: у колонці `error` лежить сира відповідь
    чужого сервісу, і назовні вона стала б витоком подробиць нашої конфігурації.
    Те саме рішення й з тієї ж причини — у `NotificationDeliveryRead`
    (`app/schemas/notification.py`).
    """

    status: DeliveryStatus
    failure: DeliveryFailure | None
    attempted_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True, slots=True)
class ChannelView:
    """Канал разом із прив'язаним акаунтом (якщо він є).

    Потрібен рівно для відповіді API: сам по собі `notification_channels` знає
    про Telegram лише `chat_id` у JSONB, а показати людині треба @username і
    коли саме прив'язку завершено.
    """

    channel: NotificationChannel
    telegram: TelegramAccount | None
    email: EmailAddress | None = None
    #: Остання спроба доставки в цей канал; `None` — у канал ще нічого не слали.
    last_delivery: LastDelivery | None = None

    @property
    def linked_at(self) -> datetime | None:
        """Коли прив'язку завершено — у кожного каналу це своя колонка.

        У web-push другої половини прив'язки немає взагалі: підписку створює
        браузер, і канал готовий у момент створення. Тому тут — `created_at`,
        а не `None`: «прив'язку не завершено» було б неправдою.
        """
        if self.telegram is not None:
            return self.telegram.linked_at
        if self.email is not None:
            return self.email.confirmed_at
        if self.channel.type is ChannelType.WEBPUSH:
            return self.channel.created_at
        return None


@dataclass(frozen=True, slots=True)
class LinkToken:
    """Одноразовий код прив'язки й коли він згорить."""

    token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class EmailInvitation:
    """Надіслане запрошення підтвердити адресу — або вже готовий канал.

    `confirmed=True` буває рівно в одному випадку: підтверджений користувач
    підключив власну адресу логіна, і листа не було взагалі. Строку життя коду
    в цьому разі немає, бо немає й коду, — звідси `expires_at: None`.
    """

    email: str
    expires_at: datetime | None
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class WebPushSubscription:
    """Підписка браузера — рівно те, що віддає `pushManager.subscribe()`.

    Структурно збігається з `app.webpush.PushSubscription`, тож їде в
    транспорт як є. Живе в `notification_channels.config`, а не в окремій
    таблиці: у ній не було б жодної колонки, якої немає тут.
    """

    endpoint: str
    p256dh: str
    auth: str

    def as_config(self) -> dict[str, Any]:
        """Форма, у якій підписка лежить у JSONB (`docs/schema.md`)."""
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    """Адреса вебхука разом із секретом підпису.

    Структурно збігається з `app.webhook.WebhookTarget`, тож їде в транспорт
    як є. Живе в `notification_channels.config` з тієї ж причини, що й
    підписка push: окрема таблиця не мала б жодної колонки, якої немає тут.

    ⚠️ Секрет — справжній секрет, і назовні він виходить рівно один раз, у
    відповіді на створення каналу. `NotificationChannelRead` його не має й
    мати не повинен (`app/api/routes/channels.py`).
    """

    url: str
    secret: str

    def as_config(self) -> dict[str, Any]:
        """Форма, у якій канал лежить у JSONB."""
        return {"url": self.url, "secret": self.secret}


class ChannelService:
    """Канали сповіщень у межах одного користувача."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: int) -> list[ChannelView]:
        """Канали користувача, найновіші згори."""
        channels = list(
            await self._session.scalars(
                select(NotificationChannel)
                .where(NotificationChannel.user_id == user_id)
                .order_by(NotificationChannel.created_at.desc(), NotificationChannel.id.desc())
            )
        )
        if not channels:
            return []
        # Акаунтів і адрес у користувача одиниці, тож зіставляємо в пам'яті, а
        # не приводимо JSONB до bigint у SQL заради JOIN.
        accounts = {
            account.id: account
            for account in await self._session.scalars(
                select(TelegramAccount).where(TelegramAccount.user_id == user_id)
            )
        }
        addresses = {
            address.id: address
            for address in await self._session.scalars(
                select(EmailAddress).where(EmailAddress.user_id == user_id)
            )
        }
        last = await self._last_deliveries([channel.id for channel in channels])
        return [
            ChannelView(
                channel=channel,
                telegram=_matching(channel, "telegram_account_id", accounts),
                email=_matching(channel, "email_address_id", addresses),
                last_delivery=last.get(channel.id),
            )
            for channel in channels
        ]

    async def _last_deliveries(self, channel_ids: Sequence[int]) -> dict[int, LastDelivery]:
        """Остання спроба доставки в кожен із каналів — одним запитом.

        `DISTINCT ON` замість підзапиту на канал: рядків на сторінці каналів
        одиниці, а так це один прохід по `ix_notification_deliveries_channel_id`.

        «Остання» — за `id DESC`, а не за `created_at DESC`: `created_at` у пачки
        доставок один на всі (їх створює один `INSERT`), і сортування за ним
        лишало б вибір рядка на розсуд планувальника. `id` монотонний, тож
        «остання» завжди означає одне й те саме.

        Каналів без жодної доставки в результаті просто немає — це не помилка, а
        «щойно підключили, ще нічого не слали».
        """
        if not channel_ids:
            return {}
        rows = await self._session.execute(
            select(
                NotificationDelivery.channel_id,
                NotificationDelivery.status,
                NotificationDelivery.failure,
                NotificationDelivery.created_at,
                NotificationDelivery.sent_at,
            )
            .where(NotificationDelivery.channel_id.in_(channel_ids))
            .distinct(NotificationDelivery.channel_id)
            .order_by(NotificationDelivery.channel_id, NotificationDelivery.id.desc())
        )
        return {
            channel_id: LastDelivery(
                status=status,
                failure=failure,
                attempted_at=created_at,
                sent_at=sent_at,
            )
            for channel_id, status, failure, created_at, sent_at in rows
        }

    async def _limits_for(self, user_id: int) -> PlanLimits:
        """Числа й дозволи полиці, на якій сидить власник.

        Копія `FilterService._limits_for()` за формою й за причинами: окремий
        запит саме за колонкою `plan`, а не `select(User)`, щоб не класти
        користувача в identity map сесії заради одного поля. `None`
        (користувача не існує) розбирати окремо не треба — `resolve()`
        fail-open віддає `paid`, тобто «як досі».
        """
        plan = await self._session.scalar(select(User.plan).where(User.id == user_id))
        return PlanLimits.resolve(plan or DEFAULT_PLAN)

    async def _ensure_webhook_allowed(self, user_id: int) -> None:
        """Полиця мусить давати вебхук — інакше 403 із людською причиною.

        🔴 **Перевірка стоїть тут, на межі мутації, і ніде більше.** Її два
        місця виклику — створення каналу (`connect_webhook()`) і перевірка
        **вимкненого** каналу (`send_test()`, яка вмикає його назад), тобто
        рівно ті дві точки, де вебхук у людини з'являється або оживає. Це та сама межа, що в
        фільтрів і стежень (`app/services/plans.py`): полиця відбирає
        майбутнє, а не наявне.

        ⚠️ **Чого тут свідомо немає — перевірки в шляху доставки.**
        `app/services/delivery.py` і `app/tasks/delivery.py` про полицю не
        знають і знати не мають: хто вже налаштував вебхук на `free`,
        продовжує його отримувати. Перенести цей рядок туди означало б мовчки
        забрати канал, який працював, — а це рівно те, чого рішення уникає.
        Тест `test_free_plan_keeps_delivering_to_existing_webhook`
        (`tests/test_channel_plan_limits.py`) падає, щойно хтось це зробить.
        """
        if not (await self._limits_for(user_id)).webhook_allowed:
            raise WebhookPlanRequiredError

    async def get_owned(self, user_id: int, channel_id: int) -> NotificationChannel:
        """Один канал користувача. Чужий або неіснуючий → `ChannelNotFoundError`."""
        instance = await self._session.scalar(
            select(NotificationChannel).where(
                NotificationChannel.id == channel_id,
                NotificationChannel.user_id == user_id,
            )
        )
        if instance is None:
            raise ChannelNotFoundError
        return instance

    async def disconnect(self, user_id: int, channel_id: int) -> None:
        """Від'єднати канал: він зникає, історія сповіщень лишається.

        Разом з каналом видаляється і його прив'язка — рядок `telegram_accounts`
        або `email_addresses`. Для Telegram інакше `telegram_chat_id` (він
        UNIQUE на всю базу) назавжди лишився б за цим користувачем, і
        прив'язати той самий чат ще раз не вийшло б. Для пошти інакше лишилася б
        підтверджена адреса без каналу — тобто мовчазна згода на розсилку, яку
        людина щойно скасувала.

        `notification_deliveries.channel_id` — `ON DELETE SET NULL`, тож рядки
        історії лишаються (а разом з ними й `channel_type` — чим саме тоді
        доставили). Захист від повторної відправки від'єднання не чіпає взагалі:
        він живе в самій події, а не в доставці (`docs/schema.md`).
        """
        channel = await self.get_owned(user_id, channel_id)
        account_id = telegram_account_id(channel)
        address_id = email_address_id(channel)
        await self._session.delete(channel)
        if account_id is not None:
            await self._session.execute(
                delete(TelegramAccount).where(
                    TelegramAccount.id == account_id, TelegramAccount.user_id == user_id
                )
            )
        if address_id is not None:
            await self._session.execute(
                delete(EmailAddress).where(
                    EmailAddress.id == address_id, EmailAddress.user_id == user_id
                )
            )
        await self._session.commit()
        logger.info("Канал %s від'єднано (user_id=%s)", channel_id, user_id)

    async def issue_telegram_link_token(self, user_id: int) -> LinkToken:
        """Видати новий одноразовий код прив'язки.

        Попередні незавершені запрошення користувача видаляються: живий код
        має бути один, інакше стара вкладка з чужим уже посиланням
        прив'язувала б чат «навпіл».
        """
        await self._session.execute(
            delete(TelegramAccount).where(
                TelegramAccount.user_id == user_id, TelegramAccount.linked_at.is_(None)
            )
        )
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        expires_at = datetime.now(UTC) + timedelta(seconds=settings.telegram_link_token_ttl_seconds)
        self._session.add(
            TelegramAccount(user_id=user_id, link_token=token, link_token_expires_at=expires_at)
        )
        await self._session.commit()
        logger.info("Видано код прив'язки Telegram (user_id=%s)", user_id)
        return LinkToken(token=token, expires_at=expires_at)

    async def issue_email_confirmation(
        self, user: User, email: str, transport: MailTransport | None
    ) -> EmailInvitation:
        """Створити запрошення підтвердити адресу й надіслати на неї лист.

        Гарантії ті самі, що в коді прив'язки Telegram: попередні незавершені
        запрошення користувача видаляються (живий код завжди один), новий
        живе обмежений час і гасне після використання.

        Лист надсилається **тут**, а не в маршруті, і невдала відправка
        скасовує запрошення цілком: рядок із живим кодом, лист до якого не
        поїхав, — це заблокована на хвилину форма й нуль користі.

        **Виняток — власна адреса логіна в підтвердженого користувача.** Там
        листа немає взагалі: доступ до цієї скриньки людина щойно довела тим
        самим механізмом (`app/services/email_verification.py`), і другий лист
        нічого б не додав, крім кроку. Тому й `transport` тут може бути `None`:
        SMTP потрібен рівно тоді, коли справді треба щось надіслати.
        """
        normalized = normalize_email(email)
        confirmed = await self._session.scalar(
            select(EmailAddress).where(
                EmailAddress.user_id == user.id,
                EmailAddress.email == normalized,
                EmailAddress.confirmed_at.is_not(None),
            )
        )
        if confirmed is not None:
            raise EmailAlreadyConfirmedError

        if user.is_email_verified and normalized == user.email:
            return await self._connect_account_email(user)

        if transport is None:
            raise EmailUnavailableError
        sender = MailSender(transport)
        await self._guard_confirmation_rate(user.id)
        await self._session.execute(
            delete(EmailAddress).where(
                EmailAddress.user_id == user.id, EmailAddress.confirmed_at.is_(None)
            )
        )
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        expires_at = datetime.now(UTC) + timedelta(seconds=settings.email_confirm_token_ttl_seconds)
        invitation = EmailAddress(
            user_id=user.id,
            email=normalized,
            confirm_token=token,
            confirm_token_expires_at=expires_at,
            unsubscribe_token=secrets.token_urlsafe(_TOKEN_BYTES),
        )
        self._session.add(invitation)
        await self._session.commit()

        message = build_confirmation_email(
            normalized,
            confirm_url=confirm_url(token),
            ttl_hours=max(settings.email_confirm_token_ttl_seconds // 3600, 1),
        )
        try:
            await sender.send(message)
        except MailError as exc:
            # Запрошення без листа гірше за його відсутність: наступна спроба
            # впиралася б у паузу проти зловживань.
            await self._session.delete(invitation)
            await self._session.commit()
            raise email_api_error(exc) from exc

        logger.info("Надіслано лист підтвердження адреси (user_id=%s)", user.id)
        return EmailInvitation(email=normalized, expires_at=expires_at)

    async def _connect_account_email(self, user: User) -> EmailInvitation:
        """Підключити пошту акаунта без листа — вона вже підтверджена.

        Людина підтвердила пошту акаунта, обрала засобом сповіщення «емейл» і
        лишила ту саму адресу — далі має початися доставка, а не ще один лист.

        Рядок створюємо без коду підтвердження й одразу віддаємо спільній
        `confirm_invitation`: там і прибирання попередніх адрес (одна на
        користувача), і `confirmed_at`, і вмикання каналу. Зробити те саме
        «своїми руками» тут означало б другу копію тих самих чотирьох дій — і
        першу ж правку, зроблену лише в одному місці.
        """
        address = EmailAddress(
            user_id=user.id,
            email=user.email,
            unsubscribe_token=secrets.token_urlsafe(_TOKEN_BYTES),
        )
        self._session.add(address)
        # `flush`, а не `commit`: `confirm_invitation` прибирає інші адреси
        # користувача «крім цієї», тобто їй потрібен уже виданий `address.id`.
        await self._session.flush()
        await confirm_invitation(self._session, address)
        await self._session.commit()

        logger.info("Пошту акаунта підключено як канал без листа (user_id=%s)", user.id)
        return EmailInvitation(email=user.email, expires_at=None, confirmed=True)

    async def subscribe_webpush(
        self, user_id: int, subscription: WebPushSubscription
    ) -> NotificationChannel:
        """Зберегти підписку браузера як канал доставки.

        **Ідемпотентно за `endpoint`.** Той самий браузер, який відкрив
        сторінку вдруге, не заводить другий канал: `endpoint` і є ідентифікатор
        підписки. А от різні пристрої — це різні канали, і так і має бути:
        людина з телефоном і ноутбуком чекає сповіщення на обидва.

        Повторна підписка ще й **вмикає** канал назад. Типовий шлях сюди —
        «підписка протухла, канал вимкнувся, браузер видав нову»: у цьому разі
        `endpoint` буде інший, але якщо push-сервіс повернув той самий,
        лишати канал вимкненим було б просто помилкою.
        """
        existing = await self._session.scalar(
            select(NotificationChannel).where(
                NotificationChannel.user_id == user_id,
                NotificationChannel.type == ChannelType.WEBPUSH,
                NotificationChannel.config["endpoint"].astext == subscription.endpoint,
            )
        )
        if existing is not None:
            existing.config = subscription.as_config()
            existing.is_active = True
            await self._session.commit()
            logger.info("Підписку web-push оновлено (user_id=%s, channel=%s)", user_id, existing.id)
            return existing

        channel = NotificationChannel(
            user_id=user_id,
            type=ChannelType.WEBPUSH,
            config=subscription.as_config(),
            is_active=True,
        )
        self._session.add(channel)
        await self._session.commit()
        logger.info("Створено канал web-push (user_id=%s, channel=%s)", user_id, channel.id)
        return channel

    async def connect_webhook(self, user_id: int, url: str) -> tuple[NotificationChannel, str]:
        """Завести канал-вебхук і повернути його разом із секретом.

        Секрет генерується **тут**, а не приймається від клієнта: користувач,
        якому дозволили принести свій рядок, приносить `123456`. Повертається
        він окремим значенням, а не через модель, щоб маршрут міг віддати його
        рівно один раз і ніде більше (`app/api/routes/channels.py`).

        **Ідемпотентно за адресою** — тим самим прийомом, що й підписка push
        за `endpoint`. Повторний запит на ту саму адресу не заводить другий
        канал, **обертає секрет** і вмикає канал назад, якщо той вимкнувся.
        Обертання свідоме: секрет видається один раз, і «підключити ту саму
        адресу ще раз» — це єдиний спосіб відновити загублений. Ціна відома й
        прийнятна: до того, як новий секрет пропишуть у приймача, його
        перевірка підпису падатиме, тобто загубити секрет тепер коштує паузи в
        доставці, а не вічно дійсного ключа.

        Адресу перевіряє `validate_url` (`app/webhook/url.py`) ще до запису:
        канал, що падає на кожній доставці, гірший за відмову при створенні.

        **Полиця перевіряється першою** — раніше за адресу. Людині, якій
        вебхук не належить за тарифом, безглуздо спершу розповідати, що в неї
        `localhost` у полі: причина відмови одна, і вона не в адресі.
        Ідемпотентне повернення на ту саму адресу теж проходить крізь гейт —
        воно **вмикає** канал назад, а це і є друга половина межі.
        """
        await self._ensure_webhook_allowed(user_id)
        target = WebhookConfig(
            url=validate_url(url, allow_http=settings.webhook_allow_http),
            secret=generate_secret(),
        )
        existing = await self._session.scalar(
            select(NotificationChannel).where(
                NotificationChannel.user_id == user_id,
                NotificationChannel.type == ChannelType.WEBHOOK,
                NotificationChannel.config["url"].astext == target.url,
            )
        )
        if existing is not None:
            existing.config = target.as_config()
            existing.is_active = True
            await self._session.commit()
            logger.info("Секрет вебхука оновлено (user_id=%s, channel=%s)", user_id, existing.id)
            return existing, target.secret

        channel = NotificationChannel(
            user_id=user_id,
            type=ChannelType.WEBHOOK,
            config=target.as_config(),
            is_active=True,
        )
        self._session.add(channel)
        await self._session.commit()
        logger.info("Створено канал webhook (user_id=%s, channel=%s)", user_id, channel.id)
        return channel, target.secret

    async def unsubscribe_webpush(self, user_id: int, endpoint: str) -> bool:
        """Забути підписку цього браузера. `False` — її вже не було.

        Саме видалення, а не `is_active = false`: «відписатися» має означати
        «сюди більше нічого не прийде». Вимкнений канал — це інший стан, у який
        канал потрапляє **сам** (підписка протухла), і в інтерфейсі він
        читається як «полагодь мене», а не як «я цього не хочу».

        Помилки тут немає навіть якщо каналу не знайшлося: людина, яка
        натиснула «відписатися» двічі, має обидва рази побачити «готово».
        """
        channel = await self._session.scalar(
            select(NotificationChannel).where(
                NotificationChannel.user_id == user_id,
                NotificationChannel.type == ChannelType.WEBPUSH,
                NotificationChannel.config["endpoint"].astext == endpoint,
            )
        )
        if channel is None:
            return False
        await self._session.delete(channel)
        await self._session.commit()
        logger.info("Підписку web-push видалено (user_id=%s)", user_id)
        return True

    async def _guard_confirmation_rate(self, user_id: int) -> None:
        """Не давати слати листи на чужі адреси частіше, ніж раз на хвилину."""
        recent = await self._session.scalar(
            select(EmailAddress.created_at)
            .where(
                EmailAddress.user_id == user_id,
                EmailAddress.confirmed_at.is_(None),
                EmailAddress.created_at > datetime.now(UTC) - _CONFIRMATION_MIN_INTERVAL,
            )
            .limit(1)
        )
        if recent is not None:
            raise EmailConfirmationThrottledError

    async def send_test(
        self,
        user_id: int,
        channel_id: int,
        *,
        telegram: TelegramTransport | None = None,
        mail: MailTransport | None = None,
        push: WebPushTransport | None = None,
        webhook: WebhookTransport | None = None,
    ) -> None:
        """Надіслати тестове повідомлення у свій канал.

        Транспорти приходять сюди всі чотири, і кожен може бути `None`: який із
        них знадобиться, видно лише після того, як канал знайдено, а падати
        503-ю через ненастроєний Telegram у відповідь на перевірку **пошти**
        було б безглуздо.

        Успішна перевірка **вмикає** канал назад: типовий шлях сюди — «бот був
        заблокований, канал вимкнувся, користувач розблокував і перевіряє».
        Змушувати його після цього перепідключати канал було б знущанням.

        ⚠️ **Саме тому вимкнений вебхук проходить крізь межу полиці, а
        ввімкнений — ні.** Перевірка активного каналу нічого не створює й
        нічого не оживляє, тож на `free` вона лишається дозволеною: людина з
        успадкованим вебхуком має могти переконатися, що він живий. А от
        перевірка **вимкненого** вебхука — це заявка на ввімкнення, і полиця
        питається до відправки, а не після: інакше сервіс постукав би в чужий
        приймач, щоб потім усе одно відповісти 403.
        """
        channel = await self.get_owned(user_id, channel_id)
        if channel.type is ChannelType.WEBHOOK and not channel.is_active:
            await self._ensure_webhook_allowed(user_id)
        if channel.type is ChannelType.EMAIL:
            await self._send_email_test(channel, mail)
        elif channel.type is ChannelType.WEBPUSH:
            await self._send_webpush_test(channel, push)
        elif channel.type is ChannelType.WEBHOOK:
            await self._send_webhook_test(channel, webhook)
        else:
            await self._send_telegram_test(channel, telegram)

        if not channel.is_active:
            channel.is_active = True
            await self._session.commit()
            logger.info("Канал %s увімкнено назад після успішної перевірки", channel.id)

    async def _send_telegram_test(
        self, channel: NotificationChannel, transport: TelegramTransport | None
    ) -> None:
        if transport is None:
            raise TelegramUnavailableError
        chat_id = telegram_chat_id(channel)
        if chat_id is None:
            raise TelegramSendFailedError("Канал ще не прив'язаний до чату Telegram")

        try:
            await TelegramSender(transport).send(chat_id, build_test_message())
        except TelegramBlockedError as exc:
            await self.deactivate(channel, reason=f"тестове повідомлення відхилено ({exc})")
            raise TelegramChannelBlockedError from exc
        except TelegramAuthError as exc:
            logger.warning("Telegram-бот не налаштований: %s", exc)
            raise TelegramUnavailableError() from exc
        except TelegramError as exc:
            logger.warning("Telegram не прийняв тестове повідомлення: %s", exc)
            raise TelegramSendFailedError() from exc

    async def _send_email_test(
        self, channel: NotificationChannel, transport: MailTransport | None
    ) -> None:
        """Тестовий лист у свій канал.

        `reason` деактивації навмисно тягне за собою текст винятку: він іде
        рівно в `logger.warning` всередині `deactivate()` і нікуди більше —
        ні у відповідь, ні в БД. А от в APIError текст SMTP не потрапляє
        взагалі, і чому — у докстрінгу `_email_api_error`.
        """
        if transport is None:
            raise EmailUnavailableError
        address = channel_email(channel)
        token = channel_unsubscribe_token(channel)
        if address is None or token is None:
            raise EmailSendFailedError("Канал ще не має підтвердженої поштової адреси")

        message = build_test_email(address, unsubscribe_url=unsubscribe_url(token))
        try:
            await MailSender(transport).send(message)
        except MailRejectedError as exc:
            await self.deactivate(channel, reason=f"адресу відхилено остаточно ({exc})")
            raise EmailChannelRejectedError from exc
        except MailError as exc:
            raise email_api_error(exc) from exc

    async def _send_webpush_test(
        self, channel: NotificationChannel, transport: WebPushTransport | None
    ) -> None:
        if transport is None:
            raise WebPushUnavailableError
        subscription = channel_subscription(channel)
        if subscription is None:
            raise WebPushSendFailedError("Канал не має підписки на push")

        try:
            await WebPushSender(transport).send(subscription, build_test_push().payload)
        except WebPushGoneError as exc:
            await self.deactivate(channel, reason=f"підписка більше не діє ({exc})")
            raise WebPushSubscriptionGoneError from exc
        except (WebPushAuthError, WebPushNotConfiguredError, WebPushConfigError) as exc:
            logger.warning("Web-push не налаштований: %s", exc)
            raise WebPushUnavailableError() from exc
        except WebPushError as exc:
            logger.warning("Push-сервіс не прийняв тестове повідомлення: %s", exc)
            raise WebPushSendFailedError() from exc

    async def _send_webhook_test(
        self, channel: NotificationChannel, transport: WebhookTransport | None
    ) -> None:
        """Перевірочний POST у свій вебхук.

        Той самий конверт і той самий підпис, що в справжньої події
        (`build_test_webhook`): перевірка, яка ходить іншим шляхом, доводила б
        менше, ніж обіцяє.

        Адресу тут **перевіряють ще раз** — не тому, що не довіряємо запису в
        базі, а тому, що DNS міг змінитися після створення каналу. Робить це
        сам транспорт перед запитом; нам лишається перекласти відмову в 502, а
        не в 500: адреса чужа, і наш сервіс справний.
        """
        if transport is None:
            raise WebhookUnavailableError
        target = channel_webhook(channel)
        if target is None:
            raise WebhookSendFailedError("Канал не має адреси вебхука або секрету")

        timestamp = int(datetime.now(UTC).timestamp())
        try:
            await transport.send(target, build_test_webhook(), timestamp=timestamp)
        except WebhookGoneError as exc:
            await self.deactivate(channel, reason=f"приймач відповів 410 ({exc})")
            raise WebhookChannelRejectedError from exc
        except WebhookUrlError as exc:
            # Адреса стала недосяжною вже після створення каналу — найчастіше
            # тому, що ім'я тепер резолвиться всередину. Канал не вимикаємо:
            # DNS міняють назад так само легко, як зламали.
            logger.warning("Адреса вебхука не пройшла перевірку: %s", exc)
            raise WebhookSendFailedError(exc.message) from exc
        except WebhookRejectedError as exc:
            logger.warning("Приймач вебхука відмовив: %s", exc)
            raise WebhookSendFailedError() from exc
        except WebhookError as exc:
            logger.warning("Вебхук не доїхав: %s", exc)
            raise WebhookSendFailedError() from exc

    async def active_channels(
        self, user_id: int, *, types: Sequence[ChannelType]
    ) -> list[NotificationChannel]:
        """Усі активні канали користувача — по одному на кожен адресат доставки.

        Саме **всі**, а не перший-ліпший: подія розводиться по кожному з них
        окремим рядком доставки, і Telegram із поштою більше не витісняють один
        одного.

        `types` — те, що цей процес уміє надсилати (реєстр каналів). Канал,
        модуля до якого немає, активним не вважається: інакше подія вічно
        висіла б у черзі, чекаючи на транспорт, якого не існує.
        """
        if not types:
            return []
        return list(
            await self._session.scalars(
                select(NotificationChannel)
                .where(
                    NotificationChannel.user_id == user_id,
                    NotificationChannel.type.in_(types),
                    NotificationChannel.is_active.is_(True),
                )
                .order_by(NotificationChannel.id)
            )
        )

    async def deactivate(self, channel: NotificationChannel, *, reason: str) -> None:
        """Вимкнути канал (користувач заблокував бота) — без видалення.

        Саме вимкнути, а не видалити: історія доставок лишається пов'язаною,
        а користувач бачить у списку канал зі станом «вимкнено» і розуміє, що
        сталося.
        """
        channel.is_active = False
        await self._session.commit()
        logger.warning("Канал %s деактивовано: %s", channel.id, reason)


def _matching[Linked: (TelegramAccount, EmailAddress)](
    channel: NotificationChannel, key: str, rows: dict[int, Linked]
) -> Linked | None:
    """Рядок прив'язки, на який посилається `config[key]` каналу."""
    row_id = _config_int(channel, key)
    return rows.get(row_id) if row_id is not None else None


def _config_int(channel: NotificationChannel, key: str) -> int | None:
    """Ціле з `config`, якщо воно там є і схоже на id.

    `isinstance(True, int)` — істина, тому булеві відсіюються окремо: JSONB
    приймає що завгодно, а `config` заповнюємо не лише ми.
    """
    value = channel.config.get(key) if channel.config else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _config_str(channel: NotificationChannel, key: str) -> str | None:
    value = channel.config.get(key) if channel.config else None
    return value.strip() or None if isinstance(value, str) else None


def telegram_account_id(channel: NotificationChannel) -> int | None:
    """`config.telegram_account_id`, якщо він там є і схожий на id."""
    return _config_int(channel, "telegram_account_id")


def telegram_chat_id(channel: NotificationChannel) -> int | None:
    """`config.chat_id` — куди фізично надсилати.

    Дублюється в конфіг каналу навмисно: доставці не потрібен ще один запит у
    `telegram_accounts`, щоб дізнатися номер чату.
    """
    return _config_int(channel, "chat_id")


def email_address_id(channel: NotificationChannel) -> int | None:
    """`config.email_address_id` — на який рядок `email_addresses` посилається."""
    return _config_int(channel, "email_address_id")


def channel_email(channel: NotificationChannel) -> str | None:
    """`config.email` — куди фізично слати листи.

    Дублюється в конфіг тим самим прийомом, що й `chat_id`: доставці не
    потрібен запит у `email_addresses` заради адреси.
    """
    return _config_str(channel, "email")


def channel_unsubscribe_token(channel: NotificationChannel) -> str | None:
    """`config.unsubscribe_token` — з нього складається посилання в листі."""
    return _config_str(channel, "unsubscribe_token")


def channel_subscription(channel: NotificationChannel) -> WebPushSubscription | None:
    """Підписка з `config`, якщо вона там повна.

    Неповна підписка (немає одного з ключів) — це `None`, а не виняток:
    доставка питає `destination()` саме для того, щоб відрізнити «канал не
    налаштований» від «не поїхало». JSONB приймає що завгодно, а половина
    підписки нічим не краща за її відсутність.
    """
    endpoint = _config_str(channel, "endpoint")
    keys = channel.config.get("keys") if channel.config else None
    if endpoint is None or not isinstance(keys, dict):
        return None
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(p256dh, str) or not isinstance(auth, str) or not p256dh or not auth:
        return None
    return WebPushSubscription(endpoint=endpoint, p256dh=p256dh, auth=auth)


def channel_webhook(channel: NotificationChannel) -> WebhookConfig | None:
    """Адреса й секрет із `config`, якщо там є обидва.

    Канал без секрету — це `None`, а не «надішлемо без підпису»: єдиний спосіб
    отримувача переконатися, що запит наш, — саме підпис, і мовчки його
    прибрати означало б зламати захист, лишивши канал на вигляд робочим.
    Доставка питає `destination()` рівно для того, щоб відрізнити «канал не
    налаштований» від «не поїхало» (`app/channels/base.py`).
    """
    url = _config_str(channel, "url")
    secret = _config_str(channel, "secret")
    if url is None or secret is None:
        return None
    return WebhookConfig(url=url, secret=secret)


def normalize_email(value: str) -> str:
    """Адреса в тому вигляді, в якому вона лягає в БД.

    Нижній регістр і без пробілів по краях — так само, як нормалізується
    email при реєстрації (`app/services/auth.py`). Без цього «Vlad@Ex.com» і
    «vlad@ex.com» були б двома різними адресами, і UNIQUE не спрацював би.
    """
    return value.strip().lower()


def email_api_error(exc: MailError) -> APIError:
    """Помилка пошти → відповідь API.

    Публічна: тим самим перекладом користується підтвердження пошти акаунта
    (`app/services/email_verification.py`) — для клієнта це та сама пара
    відповідей, і другий словник кодів тільки розійшовся б із цим.

    Недійсний SMTP-доступ — це 503 «функції немає в цій конфігурації», а не
    502: винен не поштовий сервер, а наше розгортання.

    ⚠️ **Текст винятку в відповідь не потрапляє.** Це рядок від чужого сервісу
    («535 5.7.8 Resend: invalid API key», «relay access denied»), і в ньому —
    назва провайдера, коди релея й подробиці нашої конфігурації. Клієнту
    вистачає стабільного `code` (`email_not_configured` / `email_send_failed`)
    і дефолтного повідомлення класу; сирий текст іде в лог, де він і потрібен —
    для розбору інцидентів.
    """
    if isinstance(exc, (MailConfigError, MailNotConfiguredError)):
        logger.warning("Пошта не налаштована або відмовила через конфігурацію: %s", exc)
        return EmailUnavailableError()
    logger.warning("Пошта не прийняла лист: %s", exc)
    return EmailSendFailedError()
