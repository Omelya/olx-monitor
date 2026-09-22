"""`/channels/*` — канали сповіщень: Telegram, пошта, web-push.

Ізоляція користувачів тут така сама сувора, як у фільтрах: власник входить у
`WHERE` кожного запиту, а чужий канал дає **404**, а не 403.

Другу половину прив'язки робить не HTTP-клієнт із токеном, а той, хто отримав
одноразовий код: для Telegram це бот (`/start <token>`, `app/bot.py`), для
пошти — два **публічні** маршрути нижче (`/channels/email/confirm` і
`/channels/email/unsubscribe`). Автентифікації в них немає навмисно: лист
відкривають у поштовому клієнті на телефоні, де жодної сесії немає, а єдиний
доказ, хто ти, — код із посилання.

**Web-push другої половини не має.** Підписку створює браузер уже всередині
сесії, і доводити доступ ні до чого не треба: `endpoint` видав push-сервіс
саме цьому браузеру. Тому канал з'являється одним запитом `POST
/channels/webpush` — і одразу активним.

**Створення каналу вимагає підтвердженої пошти акаунта** (`VerifiedUser`) —
усі три маршрути нижче, що заводять канал. Перевірка, від'єднання й відписка
лишаються за `CurrentUser`: прибрати за собою людина має могти й без
підтвердження.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Response, status

from app.api.deps import (
    ChannelServiceDep,
    CurrentUser,
    MailDep,
    SessionDep,
    TelegramDep,
    VerifiedUser,
    WebhookDep,
    WebPushDep,
    limit_telegram_link,
)
from app.core.config import settings
from app.core.errors import error_responses
from app.schemas.channel import (
    ChannelDeliveryState,
    ChannelTestResult,
    EmailChannelCreate,
    EmailConfirmationRead,
    EmailConfirmResult,
    EmailTokenRequest,
    EmailUnsubscribeResult,
    NotificationChannelRead,
    TelegramLinkRead,
    WebhookChannelCreate,
    WebhookChannelCreated,
    WebPushKeyRead,
    WebPushSubscriptionCreate,
    WebPushUnsubscribe,
    WebPushUnsubscribeResult,
)
from app.services.channels import (
    ChannelView,
    EmailConfirmationExpiredError,
    EmailConfirmationNotFoundError,
    LastDelivery,
    WebhookUnavailableError,
    WebPushSubscription,
    WebPushSubscriptionInvalidError,
    WebPushUnavailableError,
    channel_email,
    channel_subscription,
    channel_webhook,
    telegram_chat_id,
)
from app.services.email_link import ConfirmStatus, confirm_email_address, unsubscribe_by_token
from app.telegram import build_deep_link
from app.webpush import (
    PUBLIC_KEY_LENGTH,
    WebPushConfigError,
    WebPushNotConfiguredError,
    b64url_decode,
    load_public_key,
)
from app.webpush import (
    public_key as vapid_public_key,
)

router = APIRouter(prefix="/channels", tags=["channels"])

ChannelId = Path(description="Ідентифікатор каналу", ge=1, examples=[3])

_OWNERSHIP_NOTE = (
    "\n\nКанал іншого користувача дає **404**, а не 403 — щоб не можна було "
    "перебором id дізнатися, що такий об'єкт існує."
)

#: Гейт підтвердженої пошти — на всіх трьох маршрутах, що **створюють** канал.
#: Перевірка, від'єднання й відписка лишаються відкритими: прибрати за собою
#: людина має могти й без підтвердження.
_VERIFIED_NOTE = (
    "\n\n⚠️ Потрібна **підтверджена пошта акаунта**: інакше `403` з кодом "
    "`email_not_verified`. Лист замовляється в `POST /me/email/verification`. "
    "Вимога стосується лише створення каналу — перевірити, вимкнути чи "
    "від'єднати наявний можна й без підтвердження."
)


@router.get(
    "",
    response_model=list[NotificationChannelRead],
    summary="Список своїх каналів сповіщень",
    description=(
        "Тільки канали власника токена. Працюють усі чотири типи: `telegram`, "
        "`email`, `webpush` і `webhook`.\n\n"
        "Каналів `webpush` у людини стільки, скільки браузерів вона підписала: "
        "підписка прив'язана до конкретного браузера, і `endpoint` у відповіді "
        "дозволяє впізнати серед них поточний.\n\n"
        "**`last_delivery` відповідає на «мій приймач живий?»** — чим скінчилася "
        "остання спроба доставки в цей канал. `is_active` на це не відповідає: "
        "канал гасне лише на остаточній відмові (410 у вебхука, блокування бота, "
        "протухла підписка), а приймач, який падає з 500, лишає канал активним і "
        "мовчки нічого не доставляє. `null` — у канал ще нічого не слали.\n\n"
        "Зріз коштує один індексний пошук на весь список "
        "(`ix_notification_deliveries_channel_id`), тому окремого маршрута під "
        "нього немає: сторінка каналів обходиться тим самим одним запитом."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def list_channels(
    user: CurrentUser, channels: ChannelServiceDep
) -> list[NotificationChannelRead]:
    views = await channels.list_for_user(user.id)
    return [_to_read(view) for view in views]


def _to_read(view: ChannelView) -> NotificationChannelRead:
    """Канал + прив'язаний акаунт чи адреса → відповідь API.

    Складання тут, а не в схемі: `app.schemas` навмисно нічого не знає про
    сервіси, інакше пакети імпортували б одне одного по колу.
    """
    account = view.telegram
    subscription = channel_subscription(view.channel)
    webhook = channel_webhook(view.channel)
    return NotificationChannelRead(
        id=view.channel.id,
        type=view.channel.type,
        is_active=view.channel.is_active,
        telegram_chat_id=account.telegram_chat_id if account else telegram_chat_id(view.channel),
        telegram_username=account.telegram_username if account else None,
        email=view.email.email if view.email else channel_email(view.channel),
        webpush_endpoint=subscription.endpoint if subscription else None,
        # Тільки адреса. Секрет лишається в `config` і назовні не виходить —
        # див. `WebhookChannelCreated`.
        webhook_url=webhook.url if webhook else None,
        linked_at=view.linked_at,
        created_at=view.channel.created_at,
        last_delivery=_to_delivery_state(view.last_delivery),
    )


def _to_delivery_state(last: LastDelivery | None) -> ChannelDeliveryState | None:
    """Остання доставка → поле відповіді. `None` лишається `None`.

    Окрема функція, а не `model_validate`, з тієї ж причини, що й `_to_read`
    поруч: схема збирається полем за полем, тож нове поле в `LastDelivery` не
    протікає в API само собою.
    """
    if last is None:
        return None
    return ChannelDeliveryState(
        status=last.status,
        failure=last.failure,
        attempted_at=last.attempted_at,
        sent_at=last.sent_at,
    )


@router.post(
    "/telegram/link-token",
    response_model=TelegramLinkRead,
    status_code=status.HTTP_201_CREATED,
    summary="Отримати посилання прив'язки Telegram",
    description=(
        "Видає одноразовий код і `deep_link` виду "
        "`https://t.me/<bot>?start=<token>`. Користувач відкриває посилання, "
        "бот отримує `/start <token>` — і канал готовий.\n\n"
        f"Код живе **{settings.telegram_link_token_ttl_seconds // 60} хвилин** і "
        "гасне після першого використання. Попередній невикористаний код "
        "перестає діяти: живий код у користувача завжди один.\n\n"
        "`deep_link` буває `null` — якщо сервер не знає @username бота "
        "(немає `TELEGRAM_BOT_USERNAME` і Telegram недосяжний). Тоді покажіть "
        "користувачу код і попросіть надіслати боту `/start <token>`.\n\n"
        "**Обмеження частоти** — за користувачем і за адресою запиту; на "
        "вичерпаному ліміті `429` із `Retry-After`." + _VERIFIED_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_429_TOO_MANY_REQUESTS,
    ),
    # Ліміт як залежність: обидва виміри відомі до тіла запиту (див. `deps.py`).
    dependencies=[Depends(limit_telegram_link)],
)
async def create_telegram_link_token(
    user: VerifiedUser, channels: ChannelServiceDep
) -> TelegramLinkRead:
    link = await channels.issue_telegram_link_token(user.id)
    username, url = await build_deep_link(link.token)
    return TelegramLinkRead(
        token=link.token, expires_at=link.expires_at, bot_username=username, deep_link=url
    )


@router.post(
    "/email",
    response_model=EmailConfirmationRead,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Додати адресу й надіслати лист підтвердження",
    description=(
        "Створює запрошення підтвердити адресу й одразу надсилає на неї лист "
        "із посиланням. **Каналу до підтвердження не існує**: поки людина не "
        "перейшла за посиланням, на цю адресу не йде нічого, крім цього листа.\n\n"
        f"Посилання живе **{settings.email_confirm_token_ttl_seconds // 3600} годин** і "
        "гасне після першого використання. Попереднє непідтверджене запрошення "
        "перестає діяти: живий код у користувача завжди один.\n\n"
        "202, а не 201: ресурс з'явиться, коли адресу підтвердять, а не зараз.\n\n"
        "Повторний запит частіше ніж раз на хвилину дає **429** — інакше форма "
        "перетворилася б на спосіб слати листи на чужу адресу циклом.\n\n"
        "**Виняток — власна адреса логіна.** Якщо вона збігається з **підтвердженою** "
        "поштою акаунта, листа немає взагалі: канал створюється одразу, і у відповіді "
        "приходить `confirmed: true` з `expires_at: null`. Доступ до цієї скриньки "
        "людина вже довела підтвердженням акаунта, і другий лист нічого б не додав. "
        "Статус лишається 202 і в цьому разі — щоб не роздвоювати контракт одного "
        "маршруту; що саме сталося, видно з `confirmed`." + _VERIFIED_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_429_TOO_MANY_REQUESTS,
        status.HTTP_502_BAD_GATEWAY,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def create_email_channel(
    user: VerifiedUser,
    channels: ChannelServiceDep,
    mail: MailDep,
    payload: EmailChannelCreate,
) -> EmailConfirmationRead:
    # `mail` віддається сервісу як є, разом з `None`: 503 «пошта не налаштована»
    # має прийти лише тоді, коли лист справді потрібен. Підключення власної
    # підтвердженої адреси листа не потребує й без SMTP.
    invitation = await channels.issue_email_confirmation(user, str(payload.email), mail)
    return EmailConfirmationRead(
        email=invitation.email,
        expires_at=invitation.expires_at,
        confirmed=invitation.confirmed,
    )


@router.post(
    "/email/confirm",
    response_model=EmailConfirmResult,
    summary="Підтвердити адресу за кодом із листа",
    description=(
        "**Без автентифікації**: лист відкривають у поштовому клієнті, де сесії "
        "немає, і єдиний доказ, хто ти, — сам код.\n\n"
        "Успіх створює або вмикає канал `email`. Код гасне після використання, "
        "тож повторний запит дає **404** — так само, як вигаданий код."
    ),
    responses=error_responses(
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def confirm_email_channel(
    session: SessionDep, payload: EmailTokenRequest
) -> EmailConfirmResult:
    result = await confirm_email_address(session, token=payload.token)
    if result.status is ConfirmStatus.EXPIRED:
        raise EmailConfirmationExpiredError
    if not result.ok or result.email is None:
        raise EmailConfirmationNotFoundError
    return EmailConfirmResult(email=result.email)


@router.post(
    "/email/unsubscribe",
    response_model=EmailUnsubscribeResult,
    summary="Відписатися за посиланням із листа",
    description=(
        "**Без автентифікації** — з тієї ж причини, що й підтвердження.\n\n"
        "Канал `email` зникає, адреса забувається. Відповідь **завжди 200**, "
        "навіть якщо коду не існує: людина, яка натиснула «відписатися» двічі, "
        "має обидва рази побачити «готово», а не помилку. Що саме сталося, "
        "видно з поля `email` (`null` — відписка вже була)."
    ),
    responses=error_responses(status.HTTP_422_UNPROCESSABLE_CONTENT),
)
async def unsubscribe_email_channel(
    session: SessionDep, payload: EmailTokenRequest
) -> EmailUnsubscribeResult:
    return EmailUnsubscribeResult(email=await unsubscribe_by_token(session, token=payload.token))


@router.get(
    "/webpush/key",
    response_model=WebPushKeyRead,
    summary="Публічний ключ VAPID для підписки браузера",
    description=(
        "Те, що йде в `pushManager.subscribe({applicationServerKey})`. "
        "Секретом ключ не є: браузер зберігає його разом із підпискою, а "
        "приватну половину має тільки сервер.\n\n"
        "**503 `webpush_not_configured`** — ключів немає в оточенні "
        "(`make vapid-keys`). Це штатний стан, як бот без токена: канал просто "
        "недоступний, решта сервісу працює."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def read_webpush_key(user: CurrentUser) -> WebPushKeyRead:
    try:
        return WebPushKeyRead(public_key=vapid_public_key())
    except WebPushNotConfiguredError as exc:
        raise WebPushUnavailableError from exc
    except WebPushConfigError as exc:
        raise WebPushUnavailableError(str(exc)) from exc


@router.post(
    "/webpush",
    response_model=NotificationChannelRead,
    status_code=status.HTTP_201_CREATED,
    summary="Підписати цей браузер на push",
    description=(
        "Приймає дослівно `pushManager.subscribe()` — `endpoint` і `keys`.\n\n"
        "**Ідемпотентно за `endpoint`.** Той самий браузер не заводить другий "
        "канал, а різні пристрої заводять різні: людина з телефоном і "
        "ноутбуком чекає сповіщення на обидва. Повторний запит ще й вмикає "
        "канал назад, якщо його було вимкнено.\n\n"
        "Підтвердження тут немає навмисно — на відміну від пошти: `endpoint` "
        "видав push-сервіс саме цьому браузеру, і доводити доступ ні до чого." + _VERIFIED_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def subscribe_webpush(
    user: VerifiedUser,
    channels: ChannelServiceDep,
    payload: WebPushSubscriptionCreate,
) -> NotificationChannelRead:
    if not settings.webpush_configured:
        # Зберегти підписку, у яку нічим слати, — це мовчазна обіцянка, якої
        # сервіс не виконає: канал був би активним і не працював.
        raise WebPushUnavailableError
    subscription = WebPushSubscription(
        endpoint=str(payload.endpoint), p256dh=payload.keys.p256dh, auth=payload.keys.auth
    )
    _validate_subscription(subscription)
    channel = await channels.subscribe_webpush(user.id, subscription)
    return _to_read(ChannelView(channel=channel, telegram=None))


def _validate_subscription(subscription: WebPushSubscription) -> None:
    """Перевірити ключі до того, як вони ляжуть у базу.

    Інакше крива підписка стала б активним каналом, який падає на кожній
    доставці, — а виглядало б це як «push не працює», а не як «браузер
    надіслав дурницю».
    """
    try:
        load_public_key(subscription.p256dh)
    except ValueError as exc:
        raise WebPushSubscriptionInvalidError(f"keys.p256dh: {exc}") from exc
    try:
        auth = b64url_decode(subscription.auth)
    except ValueError as exc:
        raise WebPushSubscriptionInvalidError(f"keys.auth: {exc}") from exc
    if len(auth) != 16:
        raise WebPushSubscriptionInvalidError(
            f"keys.auth має бути 16 байтів, а не {len(auth)} (p256dh — {PUBLIC_KEY_LENGTH} байтів)"
        )


@router.post(
    "/webpush/unsubscribe",
    response_model=WebPushUnsubscribeResult,
    summary="Відписати цей браузер від push",
    description=(
        "Канал зникає, підписка забувається. Відповідь **завжди 200**, навіть "
        "якщо каналу не було: людина, яка натиснула «відписатися» двічі, має "
        "обидва рази побачити «готово». Що саме сталося, видно з `removed`.\n\n"
        "Саме видалення, а не вимкнення: «вимкнено» — це стан, у який канал "
        "потрапляє сам, коли підписка протухла, і читається він як «полагодь "
        "мене», а не як «я цього не хочу».\n\n"
        "Чужу підписку від'єднати не можна: `endpoint` шукається серед каналів "
        "власника токена, тож для чужої відповідь буде `removed: false`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def unsubscribe_webpush(
    user: CurrentUser, channels: ChannelServiceDep, payload: WebPushUnsubscribe
) -> WebPushUnsubscribeResult:
    removed = await channels.unsubscribe_webpush(user.id, str(payload.endpoint))
    return WebPushUnsubscribeResult(removed=removed)


@router.post(
    "/webhook",
    response_model=WebhookChannelCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Підключити вебхук",
    description=(
        "Одна подія — один `POST` на вказану адресу, з тілом JSON і підписом "
        "`X-Webhook-Signature`.\n\n"
        "**Секрет у відповіді видно один раз.** Далі його не віддає жоден "
        "маршрут: `GET /channels` показує лише `webhook_url`. Загубили — "
        "повторіть цей запит із тією самою адресою: канал лишиться той самий, "
        "а секрет обернеться.\n\n"
        "**Ідемпотентно за адресою**, як і підписка push за `endpoint`: той "
        "самий URL не заводить другий канал і вмикає наявний назад, якщо його "
        "було вимкнено.\n\n"
        "⚠️ Адреса має вести **назовні**: `localhost`, приватні діапазони, "
        "link-local (зокрема метадані хмари) та імена без домену дають `422` "
        "з кодом `webhook_url_private_host`. Перевірка повторюється перед "
        "кожною відправкою, бо запис у DNS міняють коли завгодно.\n\n"
        "🔴 **Канал платного тарифу.** На `free` цей маршрут відповідає `403` з "
        "кодом `webhook_requires_paid_plan`: вебхук — інструмент інтеграції, і "
        "безкоштовний тариф дає замість нього Telegram, пошту й push. Чи "
        "доступний він **цій** людині, видно з `webhook_allowed` у `GET /me` — "
        "і брати треба звідти, а не тлумачити назву тарифу на клієнті.\n\n"
        "⚠️ **Наявні вебхуки на `free` продовжують працювати.** Межа стоїть на "
        "створенні й на ввімкненні, а не в шляху доставки: хто налаштував "
        "канал раніше, отримує сповіщення далі." + _VERIFIED_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def connect_webhook(
    user: VerifiedUser,
    channels: ChannelServiceDep,
    payload: WebhookChannelCreate,
) -> WebhookChannelCreated:
    if not settings.webhook_configured:
        # Зберегти канал, яким сервіс не скористається, — та сама мовчазна
        # обіцянка, що й підписка push без VAPID: активний і не працює.
        raise WebhookUnavailableError
    channel, secret = await channels.connect_webhook(user.id, str(payload.url))
    return WebhookChannelCreated(
        channel=_to_read(ChannelView(channel=channel, telegram=None)), secret=secret
    )


@router.post(
    "/{channel_id}/test",
    response_model=ChannelTestResult,
    summary="Надіслати тестове повідомлення",
    description=(
        "Найшвидший спосіб перевірити, що зв'язка «сервіс → адресат» жива. "
        "Працює для всіх чотирьох каналів: у Telegram піде повідомлення, на "
        "пошту — лист, у браузер — push, на вебхук — підписаний POST із "
        '`event.type = "test"`.\n\n'
        "Успішна перевірка вмикає канал назад, якщо його було вимкнено через "
        "блокування бота, відмову поштового сервера або протухлу підписку.\n\n"
        "⚠️ Виняток — **вимкнений вебхук на безкоштовному тарифі**: сама "
        "перевірка проходить (це не створення), але ввімкнути канал назад вона "
        "не може й відповідає `403 webhook_requires_paid_plan`. Наявні "
        "**увімкнені** вебхуки на `free` це не зачіпає — вони працюють далі." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        status.HTTP_502_BAD_GATEWAY,
        status.HTTP_503_SERVICE_UNAVAILABLE,
    ),
)
async def send_channel_test(
    user: CurrentUser,
    channels: ChannelServiceDep,
    telegram: TelegramDep,
    mail: MailDep,
    push: WebPushDep,
    webhook: WebhookDep,
    channel_id: int = ChannelId,
) -> ChannelTestResult:
    await channels.send_test(
        user.id, channel_id, telegram=telegram, mail=mail, push=push, webhook=webhook
    )
    return ChannelTestResult(delivered=True, message="Тестове повідомлення надіслано")


@router.delete(
    "/{channel_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Від'єднати канал",
    description=(
        "Канал зникає, і сповіщення сюди більше не йдуть. Історія доставок "
        "лишається (`notifications.channel_id` стає `null`), тому вже надіслані "
        "оголошення не приїдуть удруге після повторної прив'язки." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def disconnect_channel(
    user: CurrentUser,
    channels: ChannelServiceDep,
    channel_id: int = ChannelId,
) -> Response:
    await channels.disconnect(user.id, channel_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
