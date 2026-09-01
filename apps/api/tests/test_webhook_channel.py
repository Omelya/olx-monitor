"""Вебхук як канал доставки: переклад помилок, підпис і поведінка в черзі.

Три рівні, і кожен перевіряється окремо:

1. **транспорт** — який код відповіді стає яким винятком, і чи справді ми не
   ходимо за редиректами й не читаємо відповідь без стелі. Замість мережі —
   `httpx.MockTransport`, тим самим прийомом, що в `tests/test_filter_values.py`;
2. **канал** — чи перекладаються помилки вебхука в наслідки
   `app/channels/errors.py` і чи їде в тілі те, що обіцяно;
3. **черга** — головний критерій задачі: **падіння вебхука не блокує решту
   каналів**, і в історії воно видно окремим рядком зі своєю причиною.

БД справжня, мережі немає — як і в решті тестів доставки.
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import (
    ChannelRegistry,
    ChannelRejectedError,
    ChannelSender,
    ChannelSendError,
    ChannelThrottledError,
    NotificationPayload,
    TelegramChannelSender,
)
from app.channels.webhook import WebhookChannelSender
from app.models import (
    ChannelType,
    DeliveryFailure,
    DeliveryStatus,
    Listing,
    NotificationSourceKind,
    NotificationType,
)
from app.services.delivery import NotificationDispatcher
from app.telegram import TelegramSender
from app.webhook import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    HttpWebhookTransport,
    WebhookGoneError,
    WebhookRateLimitError,
    WebhookRejectedError,
    WebhookSender,
    WebhookTemporaryError,
    WebhookUrlPrivateHostError,
    sign,
    verify,
)
from tests.channel_fakes import FakeChannelSender
from tests.delivery_helpers import (
    deliveries_of,
    make_channel,
    make_email_channel,
    make_filter,
    make_listing,
    make_notification,
    make_user,
    make_webhook_channel,
)
from tests.telegram_fakes import FakeTransport, RecordingSleeper
from tests.webhook_fakes import SECRET, URL, FakeWebhookTransport

#: Публічна адреса, у яку «резолвиться» будь-яке ім'я в цьому файлі. Сам
#: резолв перевіряє `test_webhook_url.py`; тут він має просто не заважати.
PUBLIC_IP = "93.184.216.34"


async def public_resolver(_host: str, _port: int) -> Sequence[str]:
    return [PUBLIC_IP]


async def no_sleep(_seconds: float) -> None:
    """Сон, який не спить: ретраї в тестах не мають коштувати секунд."""


class Target:
    """Найпростіший `WebhookTarget` — щоб не тягнути сюди сервіс каналів."""

    def __init__(self, url: str = URL, secret: str = SECRET) -> None:
        self.url = url
        self.secret = secret


def http_transport(mock: httpx.MockTransport, **kwargs: object) -> HttpWebhookTransport:
    """Справжній транспорт, але з підставним HTTP і дозвільним резолвером."""
    return HttpWebhookTransport(transport=mock, resolve=public_resolver, **kwargs)  # type: ignore[arg-type]


def responding(status_code: int, body: str = "", **headers: str) -> httpx.MockTransport:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text=body, headers=headers or None)

    return httpx.MockTransport(handler)


def channel_sender(*errors: Exception | None) -> tuple[WebhookChannelSender, FakeWebhookTransport]:
    """Канал поверх підставного транспорту. Помилки — чергою, по одній на спробу."""
    transport = FakeWebhookTransport(*errors)
    sender = WebhookSender(transport, max_retries=0, min_interval_per_url=0, sleep=no_sleep)
    return WebhookChannelSender(sender), transport


def payload(listing: Listing, *, event_id: int | None = 1) -> NotificationPayload:
    return NotificationPayload(
        type=NotificationType.NEW_LISTING,
        listing=listing,
        source_name="Смартфони",
        source_kind=NotificationSourceKind.FILTER,
        event_id=event_id,
    )


def dispatcher(
    session: AsyncSession, telegram: FakeTransport, *extra: ChannelSender
) -> NotificationDispatcher:
    sender = TelegramSender(telegram, sleep=RecordingSleeper(), min_interval_per_chat=0)
    return NotificationDispatcher(session, ChannelRegistry([TelegramChannelSender(sender), *extra]))


# ─────────────────────────── транспорт: таблиця кодів ───────────────────────────


@pytest.mark.parametrize("status_code", [200, 201, 202, 204])
async def test_2xx_is_success(status_code: int) -> None:
    await http_transport(responding(status_code)).send(Target(), b"{}", timestamp=1)


async def test_410_is_gone() -> None:
    """Рівно 410 означає «мене більше немає»."""
    with pytest.raises(WebhookGoneError):
        await http_transport(responding(410, "gone")).send(Target(), b"{}", timestamp=1)


async def test_404_is_not_gone() -> None:
    """⚠️ 404 канал НЕ вимикає — на відміну від push.

    Найчастіший 404 у вебхуків — описка в шляху або приймач, якого ще не
    розгорнули. Вимикати за це канал означало б карати за друкарську помилку.
    """
    with pytest.raises(WebhookRejectedError):
        await http_transport(responding(404, "not found")).send(Target(), b"{}", timestamp=1)


@pytest.mark.parametrize("status_code", [400, 401, 403, 422])
async def test_4xx_is_rejected(status_code: int) -> None:
    """401/403 тут — проблема приймача, а не наша: прохід не зупиняється."""
    with pytest.raises(WebhookRejectedError):
        await http_transport(responding(status_code)).send(Target(), b"{}", timestamp=1)


@pytest.mark.parametrize("status_code", [408, 500, 502, 503])
async def test_temporary_codes_are_retryable(status_code: int) -> None:
    with pytest.raises(WebhookTemporaryError):
        await http_transport(responding(status_code)).send(Target(), b"{}", timestamp=1)


async def test_429_carries_retry_after() -> None:
    mock = responding(429, "slow down", **{"Retry-After": "12"})
    with pytest.raises(WebhookRateLimitError) as caught:
        await http_transport(mock).send(Target(), b"{}", timestamp=1)
    assert caught.value.retry_after == 12.0


async def test_429_without_retry_after_falls_back() -> None:
    with pytest.raises(WebhookRateLimitError) as caught:
        await http_transport(responding(429)).send(Target(), b"{}", timestamp=1)
    assert caught.value.retry_after > 0


@pytest.mark.parametrize("status_code", [301, 302, 307, 308])
async def test_redirects_are_refused_not_followed(status_code: int) -> None:
    """⚠️ Головна перевірка проти обходу: редирект — це відмова.

    Якби ми йшли за ним, `302 Location: http://169.254.169.254/` звів би
    нанівець усю перевірку адреси.
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(status_code, headers={"Location": "http://169.254.169.254/"})

    with pytest.raises(WebhookRejectedError, match="редирект"):
        await http_transport(httpx.MockTransport(handler)).send(Target(), b"{}", timestamp=1)
    assert seen == [URL], "за редиректом ходити не можна"


async def test_timeout_is_temporary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(WebhookTemporaryError, match="вчасно"):
        await http_transport(httpx.MockTransport(handler)).send(Target(), b"{}", timestamp=1)


async def test_huge_response_is_capped() -> None:
    """Приймач віддає багато — ми читаємо стелю, а в помилку йде ще менше."""
    mock = responding(400, "x" * 100_000)
    with pytest.raises(WebhookRejectedError) as caught:
        await http_transport(mock, max_response_bytes=1024).send(Target(), b"{}", timestamp=1)
    assert len(str(caught.value)) < 400


async def test_private_address_is_refused_before_the_request() -> None:
    """Резолв усередину — і жодного запиту не сталося."""
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        return httpx.Response(200)

    async def loopback(_host: str, _port: int) -> Sequence[str]:
        return ["127.0.0.1"]

    transport = HttpWebhookTransport(transport=httpx.MockTransport(handler), resolve=loopback)
    with pytest.raises(WebhookUrlPrivateHostError):
        await transport.send(Target(), b"{}", timestamp=1)
    assert called == []


# ──────────────────────────────── підпис ────────────────────────────────


async def test_request_carries_a_verifiable_signature() -> None:
    """Заголовки такі, що отримувач може перевірити нас за описаною схемою."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    body = b'{"hello":"world"}'
    await http_transport(httpx.MockTransport(handler)).send(Target(), body, timestamp=1_700_000_000)

    (request,) = seen
    assert request.headers[TIMESTAMP_HEADER] == "1700000000"
    assert request.headers["Content-Type"] == "application/json"
    assert verify(
        body, secret=SECRET, timestamp=1_700_000_000, signature=request.headers[SIGNATURE_HEADER]
    )


def test_signature_is_bound_to_body_secret_and_timestamp() -> None:
    """Підмінити можна що завгодно — перевірка впаде на кожному з трьох."""
    body = b'{"price":"100"}'
    signature = sign(body, secret=SECRET, timestamp=42)

    assert verify(body, secret=SECRET, timestamp=42, signature=signature)
    assert not verify(b'{"price":"1"}', secret=SECRET, timestamp=42, signature=signature)
    assert not verify(body, secret="another-secret", timestamp=42, signature=signature)
    assert not verify(body, secret=SECRET, timestamp=43, signature=signature)


# ─────────────────────── канал: переклад у наслідки черги ───────────────────────


async def test_gone_becomes_channel_rejected(db_session: AsyncSession) -> None:
    """410 → `ChannelRejectedError`, тобто канал вимикається чергою."""
    user = await make_user(db_session, "gone@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9010)
    sender, _ = channel_sender(WebhookGoneError("410"))

    with pytest.raises(ChannelRejectedError):
        await sender.send(channel, [payload(listing)])


async def test_rate_limit_becomes_throttled(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "slow@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9011)
    sender, _ = channel_sender(WebhookRateLimitError(5.0))

    with pytest.raises(ChannelThrottledError) as caught:
        await sender.send(channel, [payload(listing)])
    assert caught.value.retry_after == 5.0


@pytest.mark.parametrize(
    ("error", "olx_id"),
    [
        (WebhookRejectedError("403"), 9012),
        (WebhookTemporaryError("500"), 9013),
        (WebhookUrlPrivateHostError("резолвиться в 127.0.0.1"), 9014),
    ],
    ids=["rejected", "temporary", "private-host"],
)
async def test_everything_else_is_a_plain_send_error(
    db_session: AsyncSession, error: Exception, olx_id: int
) -> None:
    """⚠️ `ChannelUnavailableError` звідси не летить ніколи.

    Він зупиняє весь прохід доставки, і дозволити йому вилетіти тут означало б
    дати будь-кому вимкнути доставку всім, вписавши URL, що віддає 403.
    """
    user = await make_user(db_session, f"err-{olx_id}@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, olx_id)
    sender, _ = channel_sender(error)

    with pytest.raises(ChannelSendError):
        await sender.send(channel, [payload(listing)])


async def test_channel_without_secret_is_not_configured(db_session: AsyncSession) -> None:
    """Без секрету канал недоналаштований, а не «шлемо без підпису»."""
    user = await make_user(db_session, "nosecret@example.com")
    channel = await make_webhook_channel(db_session, user)
    channel.config = {"url": URL}
    await db_session.commit()
    sender, _ = channel_sender()

    assert sender.destination(channel) is None


async def test_destination_is_the_url(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "dest@example.com")
    channel = await make_webhook_channel(db_session, user)
    sender, _ = channel_sender()

    assert sender.destination(channel) == URL


# ────────────────────────────── тіло події ──────────────────────────────


async def test_body_carries_raw_values_and_event_id(db_session: AsyncSession) -> None:
    """Тіло — для машини: ціна рядком, подія тим самим рядком, що в базі."""
    user = await make_user(db_session, "body@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9001)
    sender, transport = channel_sender()

    await sender.send(channel, [payload(listing, event_id=777)])

    (sent,) = transport.sent
    body = sent.json()
    assert body["version"] == 1
    assert body["event"]["id"] == 777
    assert body["event"]["type"] == "new_listing"
    assert body["listing"]["olx_id"] == 9001
    assert body["listing"]["price"] == "25000.00", "гроші рядком, не float"
    assert body["listing"]["currency"] == "UAH"
    assert body["source"] == {"kind": "filter", "name": "Смартфони"}


async def test_body_has_no_seller_name(db_session: AsyncSession) -> None:
    """⚠️ Ім'я продавця-фізособи у вебхук не вивозиться (§12.1 competitors)."""
    user = await make_user(db_session, "gdpr@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9002, seller_name="Петро Іванович")
    sender, transport = channel_sender()

    await sender.send(channel, [payload(listing)])

    (sent,) = transport.sent
    assert "Петро" not in sent.body.decode("utf-8")
    assert sent.json()["listing"]["seller"] == {"is_business": False}


async def test_missing_values_are_null_not_absent(db_session: AsyncSession) -> None:
    """Ключі стабільні: чого немає — те `null`, а не зникає."""
    user = await make_user(db_session, "nulls@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9003, price=None, currency=None, city_name=None)
    sender, transport = channel_sender()

    await sender.send(channel, [payload(listing)])

    body = transport.sent[0].json()
    assert body["listing"]["price"] is None
    assert body["listing"]["currency"] is None
    assert body["listing"]["location"]["city"] is None
    assert body["price_change"] is None


async def test_signature_matches_the_body_we_sent(db_session: AsyncSession) -> None:
    """Підпис рахується від тих самих байтів, що поїхали в тілі."""
    user = await make_user(db_session, "sig@example.com")
    channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9004)
    sender, transport = channel_sender()

    await sender.send(channel, [payload(listing)])

    (sent,) = transport.sent
    assert verify(sent.body, secret=SECRET, timestamp=sent.timestamp, signature=sent.signature)


# ───────────────────── черга: критерій готовності задачі ─────────────────────


async def test_webhook_failure_does_not_block_other_channels(db_session: AsyncSession) -> None:
    """**Критерій роадмапу.** Вебхук віддав 500 — Telegram і пошта доїхали.

    Той самий сценарій, що `test_one_broken_channel_does_not_stop_the_other` у
    `test_delivery.py`, але з четвертим каналом: у черзі він поводиться рівно
    так само, як три наявні, і жодного `if` для нього в циклі доставки немає.
    """
    user = await make_user(db_session, "resilient-hook@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9100)
    notification = await make_notification(db_session, user, instance, listing)

    telegram = FakeTransport()
    email = FakeChannelSender(ChannelType.EMAIL)
    hook, hook_transport = channel_sender(WebhookTemporaryError("приймач відповів 500: boom"))

    report = await dispatcher(db_session, telegram, email, hook).run()

    assert report.sent == 2, "Telegram і пошта доїхали"
    assert report.failed == 1, "вебхук — ні"
    assert hook_transport.attempts == 1

    await db_session.refresh(notification)
    # Хоч кудись доїхало — подія `sent`, але деталі зберігають обидві правди.
    assert notification.delivery_status is DeliveryStatus.SENT

    rows = {row.channel_type: row for row in await deliveries_of(db_session, notification)}
    assert set(rows) == {ChannelType.TELEGRAM, ChannelType.EMAIL, ChannelType.WEBHOOK}
    assert rows[ChannelType.TELEGRAM].status is DeliveryStatus.SENT
    assert rows[ChannelType.EMAIL].status is DeliveryStatus.SENT

    failed = rows[ChannelType.WEBHOOK]
    assert failed.status is DeliveryStatus.FAILED
    assert failed.failure is DeliveryFailure.SEND_FAILED
    assert failed.error is not None and "500" in failed.error


async def test_webhook_alone_delivers(db_session: AsyncSession) -> None:
    """Вебхук сам по собі — повноцінний канал, а не додаток до інших."""
    user = await make_user(db_session, "hook-only@example.com")
    instance = await make_filter(db_session, user)
    await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9102)
    notification = await make_notification(db_session, user, instance, listing)
    hook, transport = channel_sender()

    report = await NotificationDispatcher(db_session, ChannelRegistry([hook])).run()

    assert report.sent == 1
    assert [sent.url for sent in transport.sent] == [URL]
    await db_session.refresh(notification)
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_gone_receiver_deactivates_only_its_own_channel(db_session: AsyncSession) -> None:
    """410 вимикає вебхук — і не чіпає інші канали того самого користувача."""
    user = await make_user(db_session, "deact@example.com")
    instance = await make_filter(db_session, user)
    telegram_channel = await make_channel(db_session, user)
    webhook_channel = await make_webhook_channel(db_session, user)
    listing = await make_listing(db_session, 9101)
    await make_notification(db_session, user, instance, listing)

    telegram = FakeTransport()
    hook, _ = channel_sender(WebhookGoneError("приймача більше немає (410)"))

    report = await dispatcher(db_session, telegram, hook).run()

    assert report.deactivated == 1
    await db_session.refresh(webhook_channel)
    await db_session.refresh(telegram_channel)
    assert webhook_channel.is_active is False
    assert telegram_channel.is_active is True, "чужий канал не чіпаємо"


async def test_undelivered_webhook_is_no_channel_when_secret_is_missing(
    db_session: AsyncSession,
) -> None:
    """Недоналаштований канал — це `no_channel`, а не «не поїхало».

    Різниця не косметична: `no_channel` в інтерфейсі читається як «допиши
    налаштування», а `send_failed` — як «у нас щось зламалося».
    """
    user = await make_user(db_session, "half-setup@example.com")
    instance = await make_filter(db_session, user)
    channel = await make_webhook_channel(db_session, user)
    channel.config = {"url": URL}
    await db_session.commit()
    listing = await make_listing(db_session, 9103)
    notification = await make_notification(db_session, user, instance, listing)
    hook, transport = channel_sender()

    report = await NotificationDispatcher(db_session, ChannelRegistry([hook])).run()

    assert report.failed == 1
    assert transport.attempts == 0, "без секрету навіть не намагаємось"
    rows = await deliveries_of(db_session, notification)
    assert rows[0].failure is DeliveryFailure.NO_CHANNEL
