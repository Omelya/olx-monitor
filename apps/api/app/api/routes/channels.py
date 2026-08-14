"""`/channels/*` — канали сповіщень і прив'язка Telegram.

Ізоляція користувачів тут така сама сувора, як у фільтрах: власник входить у
`WHERE` кожного запиту, а чужий канал дає **404**, а не 403.

Другу половину прив'язки — `/start <token>` — робить бот (`app/bot.py`), і в
неї немає жодного HTTP-запиту: єдиний доказ, хто ти, — одноразовий код.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Response, status

from app.api.deps import ChannelServiceDep, CurrentUser, TelegramDep, limit_telegram_link
from app.core.config import settings
from app.core.errors import error_responses
from app.schemas.channel import ChannelTestResult, NotificationChannelRead, TelegramLinkRead
from app.services.channels import ChannelView, telegram_chat_id
from app.telegram import build_deep_link

router = APIRouter(prefix="/channels", tags=["channels"])

ChannelId = Path(description="Ідентифікатор каналу", ge=1, examples=[3])

_OWNERSHIP_NOTE = (
    "\n\nКанал іншого користувача дає **404**, а не 403 — щоб не можна було "
    "перебором id дізнатися, що такий об'єкт існує."
)


@router.get(
    "",
    response_model=list[NotificationChannelRead],
    summary="Список своїх каналів сповіщень",
    description=(
        "Тільки канали власника токена. У MVP реально працює лише `telegram`; "
        "`email` і `webpush` існують у схемі, але не створюються."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED),
)
async def list_channels(
    user: CurrentUser, channels: ChannelServiceDep
) -> list[NotificationChannelRead]:
    views = await channels.list_for_user(user.id)
    return [_to_read(view) for view in views]


def _to_read(view: ChannelView) -> NotificationChannelRead:
    """Канал + прив'язаний акаунт → відповідь API.

    Складання тут, а не в схемі: `app.schemas` навмисно нічого не знає про
    сервіси, інакше пакети імпортували б одне одного по колу.
    """
    account = view.telegram
    return NotificationChannelRead(
        id=view.channel.id,
        type=view.channel.type,
        is_active=view.channel.is_active,
        telegram_chat_id=account.telegram_chat_id if account else telegram_chat_id(view.channel),
        telegram_username=account.telegram_username if account else None,
        linked_at=account.linked_at if account else None,
        created_at=view.channel.created_at,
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
        "вичерпаному ліміті `429` із `Retry-After`."
    ),
    responses=error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_429_TOO_MANY_REQUESTS),
    # Ліміт як залежність: обидва виміри відомі до тіла запиту (див. `deps.py`).
    dependencies=[Depends(limit_telegram_link)],
)
async def create_telegram_link_token(
    user: CurrentUser, channels: ChannelServiceDep
) -> TelegramLinkRead:
    link = await channels.issue_telegram_link_token(user.id)
    username, url = await build_deep_link(link.token)
    return TelegramLinkRead(
        token=link.token, expires_at=link.expires_at, bot_username=username, deep_link=url
    )


@router.post(
    "/{channel_id}/test",
    response_model=ChannelTestResult,
    summary="Надіслати тестове повідомлення",
    description=(
        "Найшвидший спосіб перевірити, що зв'язка «бот → чат» жива.\n\n"
        "Успішна перевірка вмикає канал назад, якщо його було вимкнено через "
        "блокування бота." + _OWNERSHIP_NOTE
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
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
    channel_id: int = ChannelId,
) -> ChannelTestResult:
    await channels.send_test(user.id, channel_id, telegram)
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
