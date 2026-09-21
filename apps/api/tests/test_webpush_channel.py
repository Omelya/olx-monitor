"""Канал «web-push»: підписка, відписка, мертва підписка і черга доставки.

Найважливіше тут — **410/404 від push-сервісу**. У пошти деактивація каналу —
прикра подія («адреси не існує»), у push це нормальний життєвий цикл: підписки
протухають самі, без жодної дії людини — почистили дані сайту, переставили
систему, браузер вирішив, що сайт неактивний. Сервіс, який цього не враховує,
накопичує мертві адреси й довбиться в порожнечу, а push-сервіси рахують такі
запити.

Друге за важливістю — **ізоляція**. Підписка не має жодного секрету, крім
самого `endpoint`, тож усі операції над нею шукаються в межах власника токена:
чужий канал — 404, чужий endpoint — «не знайдено», а не «відписано».
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_webpush_transport
from app.channels import (
    ChannelRegistry,
    ChannelRejectedError,
    ChannelSendError,
    ChannelThrottledError,
    ChannelUnavailableError,
    EmailChannelSender,
    NotificationPayload,
    TelegramChannelSender,
    WebPushChannelSender,
)
from app.core.config import settings
from app.mail import MailSender
from app.main import app
from app.models import (
    ChannelType,
    DeliveryStatus,
    NotificationChannel,
    NotificationSourceKind,
    NotificationType,
    User,
)
from app.notifications import NBSP
from app.services.channels import channel_subscription
from app.services.delivery import NotificationDispatcher
from app.services.price_drop import PriceDrop
from app.telegram import TelegramSender
from app.webpush import (
    WebPushAuthError,
    WebPushGoneError,
    WebPushNotConfiguredError,
    WebPushRateLimitError,
    WebPushRejectedError,
    WebPushSender,
    WebPushTemporaryError,
    b64url_encode,
)
from tests.conftest import auth_headers, create_user_with_tokens, error_code
from tests.delivery_helpers import (
    ADDRESS,
    CHAT_ID,
    deliveries_of,
    make_channel,
    make_email_channel,
    make_filter,
    make_listing,
    make_notification,
    make_user,
    make_webpush_channel,
)
from tests.mail_fakes import FakeMailTransport
from tests.telegram_fakes import FakeTransport, RecordingSleeper
from tests.webpush_fakes import (
    ENDPOINT,
    UA_AUTH_SECRET,
    UA_PUBLIC_KEY,
    FakeWebPushTransport,
    subscription_json,
)

OTHER_ENDPOINT = "https://updates.push.services.mozilla.com/wpush/v2/gAAAAAother"


def push_sender(transport: FakeWebPushTransport, **kwargs: Any) -> WebPushChannelSender:
    """Канал із підставним push-сервісом і сном, який не спить."""
    kwargs.setdefault("sleep", RecordingSleeper())
    return WebPushChannelSender(WebPushSender(transport, min_interval_per_subscription=0, **kwargs))


async def _current_user(
    client: AsyncClient, session: AsyncSession, email: str
) -> tuple[User, dict[str, str]]:
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    user = await session.get(User, int((await client.get("/me", headers=headers)).json()["id"]))
    assert user is not None
    return user, headers


# ───────────────────────────── підписка (API) ─────────────────────────────


async def test_subscribing_creates_an_active_channel(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Підтвердження тут немає: endpoint видав push-сервіс саме цьому браузеру."""
    _, headers = await _current_user(client, db_session, "sub@example.com")

    response = await client.post("/channels/webpush", json=subscription_json(), headers=headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "webpush"
    assert body["is_active"] is True
    assert body["webpush_endpoint"] == ENDPOINT
    # Канал готовий одразу — «прив'язку не завершено» тут було б неправдою.
    assert body["linked_at"] is not None


async def test_the_same_browser_does_not_create_a_second_channel(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Ідемпотентність за endpoint: відкрити сторінку двічі — не подія."""
    _, headers = await _current_user(client, db_session, "twice@example.com")

    first = await client.post("/channels/webpush", json=subscription_json(), headers=headers)
    second = await client.post("/channels/webpush", json=subscription_json(), headers=headers)

    assert first.json()["id"] == second.json()["id"]
    assert len((await client.get("/channels", headers=headers)).json()) == 1


async def test_different_devices_are_different_channels(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Телефон і ноутбук — два канали: людина чекає сповіщення на обидва."""
    _, headers = await _current_user(client, db_session, "devices@example.com")

    await client.post("/channels/webpush", json=subscription_json(), headers=headers)
    await client.post("/channels/webpush", json=subscription_json(OTHER_ENDPOINT), headers=headers)

    channels = (await client.get("/channels", headers=headers)).json()
    assert {channel["webpush_endpoint"] for channel in channels} == {ENDPOINT, OTHER_ENDPOINT}


async def test_resubscribing_switches_a_dead_channel_back_on(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Типовий шлях: підписка протухла, канал вимкнувся, браузер видав нову."""
    user, headers = await _current_user(client, db_session, "revive-push@example.com")
    channel = await make_webpush_channel(db_session, user, is_active=False)

    response = await client.post("/channels/webpush", json=subscription_json(), headers=headers)

    assert response.json()["id"] == channel.id
    assert response.json()["is_active"] is True


@pytest.mark.parametrize(
    "keys",
    [
        # Правильна довжина, але це не пойнт P-256: перший байт не 0x04.
        pytest.param({"p256dh": f"C{UA_PUBLIC_KEY[1:]}", "auth": UA_AUTH_SECRET}, id="p256dh"),
        # Формально base64url, але 20 байтів замість 16.
        pytest.param({"p256dh": UA_PUBLIC_KEY, "auth": b64url_encode(b"x" * 20)}, id="auth-length"),
    ],
)
async def test_a_broken_subscription_never_reaches_the_database(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport, keys: dict[str, str]
) -> None:
    """Інакше це був би активний канал, який падає на кожній доставці."""
    _, headers = await _current_user(client, db_session, "broken@example.com")

    response = await client.post(
        "/channels/webpush", json={"endpoint": ENDPOINT, "keys": keys}, headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "webpush_subscription_invalid"
    assert (await client.get("/channels", headers=headers)).json() == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("endpoint", "not-a-url"), ("keys", {"p256dh": "short", "auth": "short"})],
)
async def test_a_malformed_body_is_rejected_by_the_schema(
    client: AsyncClient,
    db_session: AsyncSession,
    push: FakeWebPushTransport,
    field: str,
    value: object,
) -> None:
    """Перший рубіж — схема; вона ловить те, що навіть не схоже на підписку."""
    _, headers = await _current_user(client, db_session, "malformed@example.com")

    response = await client.post(
        "/channels/webpush", json={**subscription_json(), field: value}, headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_subscribing_without_vapid_keys_is_503(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Зберегти підписку, у яку нічим слати, — це обіцянка, яку не виконають."""
    _, headers = await _current_user(client, db_session, "nokeys@example.com")

    response = await client.post("/channels/webpush", json=subscription_json(), headers=headers)

    assert response.status_code == 503
    assert error_code(response) == "webpush_not_configured"


async def test_public_key_is_served_only_when_configured(
    client: AsyncClient, db_session: AsyncSession, vapid: str
) -> None:
    _, headers = await _current_user(client, db_session, "key@example.com")

    response = await client.get("/channels/webpush/key", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["public_key"] == vapid


async def test_public_key_without_configuration_is_503(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, headers = await _current_user(client, db_session, "nokey@example.com")

    response = await client.get("/channels/webpush/key", headers=headers)

    assert response.status_code == 503
    assert error_code(response) == "webpush_not_configured"


# ───────────────────────────── відписка (API) ─────────────────────────────


async def test_unsubscribing_removes_the_channel(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Саме видалення: «відписатися» = «сюди більше нічого не прийде»."""
    user, headers = await _current_user(client, db_session, "unsub@example.com")
    await make_webpush_channel(db_session, user)

    response = await client.post(
        "/channels/webpush/unsubscribe", json={"endpoint": ENDPOINT}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["removed"] is True
    assert (await client.get("/channels", headers=headers)).json() == []


async def test_unsubscribing_twice_is_still_success(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Людина, яка натиснула двічі, має обидва рази побачити «готово»."""
    user, headers = await _current_user(client, db_session, "unsub2@example.com")
    await make_webpush_channel(db_session, user)

    await client.post("/channels/webpush/unsubscribe", json={"endpoint": ENDPOINT}, headers=headers)
    repeat = await client.post(
        "/channels/webpush/unsubscribe", json={"endpoint": ENDPOINT}, headers=headers
    )

    assert repeat.status_code == 200
    assert repeat.json()["removed"] is False


async def test_unsubscribing_touches_only_this_device(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Відписка телефона не має вимикати сповіщення на ноутбуці."""
    user, headers = await _current_user(client, db_session, "one-device@example.com")
    await make_webpush_channel(db_session, user)
    await make_webpush_channel(db_session, user, endpoint=OTHER_ENDPOINT)

    await client.post("/channels/webpush/unsubscribe", json={"endpoint": ENDPOINT}, headers=headers)

    left = (await client.get("/channels", headers=headers)).json()
    assert [channel["webpush_endpoint"] for channel in left] == [OTHER_ENDPOINT]


# ─────────────────────────────── ізоляція ───────────────────────────────


async def test_a_foreign_endpoint_is_not_unsubscribed(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Endpoint — єдиний «секрет» підписки; знати його не має бути достатньо."""
    owner, _ = await _current_user(client, db_session, "owner-push@example.com")
    await make_webpush_channel(db_session, owner)
    _, attacker = await _current_user(client, db_session, "thief-push@example.com")

    response = await client.post(
        "/channels/webpush/unsubscribe", json={"endpoint": ENDPOINT}, headers=attacker
    )

    assert response.json()["removed"] is False
    assert (
        await db_session.scalar(
            select(NotificationChannel).where(NotificationChannel.user_id == owner.id)
        )
    ) is not None


async def test_the_same_endpoint_can_belong_to_two_users(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    """Спільний браузер — рідкість, але глобального UNIQUE тут немає навмисно.

    Кожен користувач підписався сам, і чужа підписка не має мовчки зникати
    через те, що хтось відкрив сервіс у тому самому профілі браузера.
    """
    _, first = await _current_user(client, db_session, "shared-a@example.com")
    _, second = await _current_user(client, db_session, "shared-b@example.com")

    await client.post("/channels/webpush", json=subscription_json(), headers=first)
    await client.post("/channels/webpush", json=subscription_json(), headers=second)

    assert len((await client.get("/channels", headers=first)).json()) == 1
    assert len((await client.get("/channels", headers=second)).json()) == 1


async def test_test_push_on_a_foreign_channel_is_404(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    owner, _ = await _current_user(client, db_session, "owner-test@example.com")
    channel = await make_webpush_channel(db_session, owner)
    _, attacker = await _current_user(client, db_session, "thief-test@example.com")

    response = await client.post(f"/channels/{channel.id}/test", headers=attacker)

    assert response.status_code == 404
    assert error_code(response) == "channel_not_found"
    assert push.sent == []


# ────────────────────────── тестове сповіщення (API) ──────────────────────────


async def test_test_push_reaches_the_subscription(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    user, headers = await _current_user(client, db_session, "check-push@example.com")
    channel = await make_webpush_channel(db_session, user)

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert push.endpoints == [ENDPOINT]
    assert settings.brand_name.encode() in push.last.payload


async def test_test_push_without_keys_is_503(client: AsyncClient, db_session: AsyncSession) -> None:
    """І це саме `webpush_not_configured`, а не «телеграм не налаштований»."""
    user, headers = await _current_user(client, db_session, "nokeys-test@example.com")
    channel = await make_webpush_channel(db_session, user)

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 503
    assert error_code(response) == "webpush_not_configured"


async def test_test_push_on_a_dead_subscription_deactivates_the_channel(
    client: AsyncClient, db_session: AsyncSession, vapid: str
) -> None:
    """410 у відповідь на перевірку — і канал чесно показує, що не працює."""
    user, headers = await _current_user(client, db_session, "gone-test@example.com")
    channel = await make_webpush_channel(db_session, user)
    app.dependency_overrides[get_webpush_transport] = lambda: FakeWebPushTransport(
        always=WebPushGoneError("410")
    )

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "webpush_subscription_gone"
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is False
    app.dependency_overrides.pop(get_webpush_transport, None)


async def test_successful_test_switches_the_channel_back_on(
    client: AsyncClient, db_session: AsyncSession, push: FakeWebPushTransport
) -> None:
    user, headers = await _current_user(client, db_session, "revive-test@example.com")
    channel = await make_webpush_channel(db_session, user, is_active=False)

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is True


async def test_a_flaky_push_service_is_502_and_the_channel_survives(
    client: AsyncClient, db_session: AsyncSession, vapid: str
) -> None:
    user, headers = await _current_user(client, db_session, "flaky-push@example.com")
    channel = await make_webpush_channel(db_session, user)
    app.dependency_overrides[get_webpush_transport] = lambda: FakeWebPushTransport(
        always=WebPushTemporaryError("connection reset")
    )

    response = await client.post(f"/channels/{channel.id}/test", headers=headers)

    assert response.status_code == 502
    assert error_code(response) == "webpush_send_failed"
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is True
    app.dependency_overrides.pop(get_webpush_transport, None)


# ──────────────────── переклад у наслідки доставки ────────────────────


async def _send(channel: NotificationChannel, sender: WebPushChannelSender, listing: Any) -> None:
    await sender.send(
        channel,
        [
            NotificationPayload(
                type=NotificationType.NEW_LISTING,
                listing=listing,
                source_name="Фільтр",
                source_kind=NotificationSourceKind.FILTER,
            )
        ],
    )


async def test_a_dead_subscription_becomes_a_rejection(db_session: AsyncSession) -> None:
    """404/410 → канал треба вимкнути; рішення ухвалює черга, канал лише каже це."""
    user = await make_user(db_session, "gone@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6001)
    transport = FakeWebPushTransport(always=WebPushGoneError("410 NotRegistered"))

    with pytest.raises(ChannelRejectedError):
        await _send(channel, push_sender(transport), listing)

    # Жодного повтору: підписки немає, повторювати немає в що.
    assert transport.attempts == 1


async def test_temporary_failure_is_retried_then_reported(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "flaky@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6002)
    transport = FakeWebPushTransport(WebPushTemporaryError("503"), WebPushTemporaryError("503"))

    await _send(channel, push_sender(transport, max_retries=2), listing)

    assert transport.attempts == 3
    assert transport.endpoints == [ENDPOINT]


async def test_exhausted_retries_are_a_plain_send_failure(db_session: AsyncSession) -> None:
    """Спроби скінчилися — доставка `failed`, але канал живий."""
    user = await make_user(db_session, "dead-service@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6003)

    with pytest.raises(ChannelSendError):
        await _send(
            channel,
            push_sender(FakeWebPushTransport(always=WebPushTemporaryError("502")), max_retries=1),
            listing,
        )


async def test_a_rejected_message_does_not_kill_the_channel(db_session: AsyncSession) -> None:
    """400/413 — не прийняли саме це повідомлення, а не підписку."""
    user = await make_user(db_session, "rejected@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6004)

    with pytest.raises(ChannelSendError) as failure:
        await _send(
            channel, push_sender(FakeWebPushTransport(always=WebPushRejectedError("413"))), listing
        )

    assert not isinstance(failure.value, ChannelRejectedError)


async def test_a_long_pause_leaves_the_notification_in_the_queue(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """429 з довгою паузою — не привід тримати воркер на чужому очікуванні."""
    monkeypatch.setattr(settings, "webpush_max_retry_after_seconds", 5.0)
    user = await make_user(db_session, "throttled@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6005)

    with pytest.raises(ChannelThrottledError) as throttled:
        await _send(
            channel,
            push_sender(FakeWebPushTransport(always=WebPushRateLimitError(120.0))),
            listing,
        )

    assert throttled.value.retry_after == 120.0


@pytest.mark.parametrize("failure", [WebPushAuthError("401"), WebPushNotConfiguredError()])
async def test_our_configuration_stops_the_run(
    db_session: AsyncSession, failure: Exception
) -> None:
    """Недійсний VAPID — не привід вимикати канали користувачів."""
    user = await make_user(db_session, "misconfigured-push@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6006)

    with pytest.raises(ChannelUnavailableError):
        await _send(channel, push_sender(FakeWebPushTransport(always=failure)), listing)


# ───────────────────────────── у черзі доставки ─────────────────────────────


async def test_a_dead_subscription_deactivates_the_channel(db_session: AsyncSession) -> None:
    """Наскрізно: 410 у черзі → доставка `failed` і канал вимкнено.

    Це не аварія, а штатний кінець життя підписки — і саме тому він має бути
    видимим у базі, а не з'їдатися ретраями.
    """
    user = await make_user(db_session, "gone-queue@example.com")
    instance = await make_filter(db_session, user)
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6100)
    notification = await make_notification(db_session, user, instance, listing)
    transport = FakeWebPushTransport(always=WebPushGoneError("410 NotRegistered"))

    registry = ChannelRegistry([push_sender(transport)])
    report = await NotificationDispatcher(db_session, registry).run()

    assert report.failed == 1
    assert report.deactivated == 1
    await db_session.refresh(channel)
    assert channel.is_active is False
    delivery = (await deliveries_of(db_session, notification))[0]
    assert delivery.status is DeliveryStatus.FAILED
    assert "410" in (delivery.error or "")


async def test_a_dead_device_does_not_take_the_live_one_down(db_session: AsyncSession) -> None:
    """Протухла підписка на телефоні не має гасити сповіщення на ноутбуці."""
    user = await make_user(db_session, "two-devices@example.com")
    instance = await make_filter(db_session, user)
    dead = await make_webpush_channel(db_session, user)
    alive = await make_webpush_channel(db_session, user, endpoint=OTHER_ENDPOINT)
    listing = await make_listing(db_session, 6101)
    await make_notification(db_session, user, instance, listing)

    class OnlyFirstIsDead(FakeWebPushTransport):
        async def send(self, subscription: Any, payload: bytes) -> None:
            if subscription.endpoint == ENDPOINT:
                raise WebPushGoneError("410")
            await super().send(subscription, payload)

    transport = OnlyFirstIsDead()
    registry = ChannelRegistry([push_sender(transport)])
    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 1
    assert report.deactivated == 1
    assert transport.endpoints == [OTHER_ENDPOINT]
    await db_session.refresh(dead)
    await db_session.refresh(alive)
    assert (dead.is_active, alive.is_active) == (False, True)


async def test_all_three_channels_deliver_the_same_event(db_session: AsyncSession) -> None:
    """Telegram + пошта + push на одній події — три доставки, і жодна не заважає іншій.

    Це і є перевірка самої межі каналів: три різні транспорти, один цикл
    доставки й нуль `if` у ньому.
    """
    user = await make_user(db_session, "all-three@example.com")
    instance = await make_filter(db_session, user)
    await make_channel(db_session, user)
    await make_email_channel(db_session, user)
    await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6200)
    notification = await make_notification(db_session, user, instance, listing)

    telegram, smtp, web = FakeTransport(), FakeMailTransport(), FakeWebPushTransport()
    registry = ChannelRegistry(
        [
            TelegramChannelSender(
                TelegramSender(telegram, sleep=RecordingSleeper(), min_interval_per_chat=0)
            ),
            EmailChannelSender(
                MailSender(smtp, min_interval_per_address=0, sleep=RecordingSleeper())
            ),
            push_sender(web),
        ]
    )

    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 3
    assert telegram.chats == [CHAT_ID]
    assert smtp.recipients == [ADDRESS]
    assert web.endpoints == [ENDPOINT]
    rows = await deliveries_of(db_session, notification)
    assert {row.channel_type for row in rows} == {
        ChannelType.TELEGRAM,
        ChannelType.EMAIL,
        ChannelType.WEBPUSH,
    }
    assert {row.status for row in rows} == {DeliveryStatus.SENT}
    assert notification.delivery_status is DeliveryStatus.SENT


async def test_one_users_push_never_reaches_another(db_session: AsyncSession) -> None:
    """Ізоляція в самій черзі: кожна подія їде лише в канали свого власника."""
    first = await make_user(db_session, "mine@example.com")
    second = await make_user(db_session, "yours@example.com")
    instance = await make_filter(db_session, first)
    await make_webpush_channel(db_session, first)
    await make_webpush_channel(db_session, second, endpoint=OTHER_ENDPOINT)
    listing = await make_listing(db_session, 6300)
    await make_notification(db_session, first, instance, listing)

    transport = FakeWebPushTransport()
    registry = ChannelRegistry([push_sender(transport)])
    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 1
    assert transport.endpoints == [ENDPOINT]


async def test_pushes_are_capped_per_subscription_per_run(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пачка з тридцяти новинок приходить порціями, а не обстрілом."""
    monkeypatch.setattr(settings, "webpush_max_messages_per_subscription_per_run", 2)
    user = await make_user(db_session, "many-push@example.com")
    instance = await make_filter(db_session, user)
    await make_webpush_channel(db_session, user)
    for index in range(4):
        listing = await make_listing(db_session, 6400 + index)
        await make_notification(db_session, user, instance, listing)

    transport = FakeWebPushTransport()
    registry = ChannelRegistry([push_sender(transport)])
    report = await NotificationDispatcher(db_session, registry).run()

    assert report.sent == 2
    assert report.postponed == 2
    assert len(transport.sent) == 2


async def test_a_half_written_subscription_is_not_a_destination(
    db_session: AsyncSession,
) -> None:
    """Половина підписки в JSONB — це «канал не налаштований», а не збій."""
    user = await make_user(db_session, "half@example.com")
    channel = await make_webpush_channel(db_session, user)
    channel.config = {"endpoint": ENDPOINT}
    await db_session.commit()

    assert channel_subscription(channel) is None
    assert push_sender(FakeWebPushTransport()).destination(channel) is None


# ──────────────────────── падіння ціни доїжджає в тіло ────────────────────────
#
# Подія «ціна впала» несе обидві ціни в собі (`app/services/price_drop.py`), і
# канал зобов'язаний віддати їх білдеру. Довго не віддавав: `send()` передавав
# лише `price_shift`, тобто подію стеження, а падіння у фільтра мовчки губилося
# — сповіщення про знижку показувало одну поточну ціну замість двох.


class RecordingPushSender(WebPushSender):
    """Відправник, який запам'ятовує **відкрите** навантаження.

    Перехоплювати треба саме тут, а не в транспорті: канал віддає готовий JSON,
    а шифрує його вже сам відправник, тож транспорт бачить шифротекст до
    ключів браузера — розібрати його в тесті нічим.
    """

    def __init__(self) -> None:
        super().__init__(
            FakeWebPushTransport(), min_interval_per_subscription=0, sleep=RecordingSleeper()
        )
        self.payloads: list[bytes] = []

    async def send(self, subscription: Any, payload: bytes) -> None:
        self.payloads.append(payload)


async def test_a_price_drop_reaches_the_push_with_both_prices(db_session: AsyncSession) -> None:
    """Канал не має губити `price_drop` дорогою до білдера."""
    user = await make_user(db_session, "drop-push@example.com")
    channel = await make_webpush_channel(db_session, user)
    listing = await make_listing(db_session, 6500)
    sender = RecordingPushSender()

    await WebPushChannelSender(sender).send(
        channel,
        [
            NotificationPayload(
                type=NotificationType.PRICE_DROP,
                listing=listing,
                source_name="Смартфони",
                source_kind=NotificationSourceKind.FILTER,
                price_drop=PriceDrop(
                    was=Decimal("29500.00"), now=Decimal("27800.00"), currency="UAH"
                ),
            )
        ],
    )

    body = json.loads(sender.payloads[0])["body"]
    assert f"29{NBSP}500{NBSP}грн → 27{NBSP}800{NBSP}грн" in body
    # Поточної ціни оголошення (25 000 грн) у тілі немає: ціни — з події.
    assert f"25{NBSP}000" not in body
