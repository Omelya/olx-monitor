"""`/channels/*`: видача коду прив'язки, список, перевірка, від'єднання.

Ізоляція користувачів перевіряється так само прискіпливо, як у фільтрах: чужий
канал має давати 404, а не 403, і жодна дія над ним не повинна проходити.

Справжнього Telegram тут немає: транспорт підмінений через залежність
(`get_telegram_transport`), тобто перевіряється весь маршрут до самої межі з
мережею.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_telegram_transport
from app.core.config import settings
from app.main import app
from app.models import (
    ChannelType,
    DeliveryStatus,
    Filter,
    Listing,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    TelegramAccount,
)
from app.services.telegram_link import link_telegram_chat
from app.telegram import TelegramBlockedError, TelegramTemporaryError
from tests.conftest import auth_headers, create_user_with_tokens, error_code, register_user
from tests.telegram_fakes import FakeTransport

BOT_USERNAME = "olx_monitor_bot"


@pytest.fixture(autouse=True)
def known_bot_username(monkeypatch: pytest.MonkeyPatch) -> None:
    """@username бота відомий — інакше код ходив би в Telegram по нього."""
    monkeypatch.setattr(settings, "telegram_bot_username", BOT_USERNAME)


@pytest.fixture
def telegram() -> Iterator[FakeTransport]:
    """Підставний транспорт замість справжнього бота."""
    transport = FakeTransport()
    app.dependency_overrides[get_telegram_transport] = lambda: transport
    yield transport
    app.dependency_overrides.pop(get_telegram_transport, None)


async def connect_telegram(
    client: AsyncClient,
    session: AsyncSession,
    headers: dict[str, str],
    *,
    chat_id: int,
    username: str | None = "vlad",
) -> int:
    """Пройти прив'язку так, як це робить жива людина, і повернути id каналу."""
    response = await client.post("/channels/telegram/link-token", headers=headers)
    assert response.status_code == 201, response.text
    result = await link_telegram_chat(
        session, token=response.json()["token"], chat_id=chat_id, username=username
    )
    assert result.ok, result.status
    channels = await client.get("/channels", headers=headers)
    assert channels.status_code == 200, channels.text
    return int(channels.json()[0]["id"])


# ────────────────────────────── доступ ──────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/channels"),
        ("POST", "/channels/telegram/link-token"),
        ("POST", "/channels/1/test"),
        ("DELETE", "/channels/1"),
    ],
)
async def test_channels_require_authentication(client: AsyncClient, method: str, path: str) -> None:
    response = await client.request(method, path)

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


# ─────────────────────────── код прив'язки ───────────────────────────


async def test_link_token_returns_deep_link(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "link@example.com")

    response = await client.post(
        "/channels/telegram/link-token", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["token"]
    assert body["bot_username"] == BOT_USERNAME
    assert body["deep_link"] == f"https://t.me/{BOT_USERNAME}?start={body['token']}"
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert expires_at > datetime.now(UTC)
    assert expires_at <= datetime.now(UTC) + timedelta(
        seconds=settings.telegram_link_token_ttl_seconds + 5
    )


async def test_link_token_without_known_bot_username_still_works(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без @username бота код усе одно видається — просто без посилання."""
    monkeypatch.setattr(settings, "telegram_bot_username", None)
    tokens = await create_user_with_tokens(client, "nobot@example.com")

    response = await client.post(
        "/channels/telegram/link-token", headers=auth_headers(tokens["access_token"])
    )

    assert response.status_code == 201, response.text
    assert response.json()["token"]
    assert response.json()["deep_link"] is None


async def test_new_token_replaces_the_previous_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Живий код у користувача рівно один: стара вкладка більше не прив'язує."""
    tokens = await create_user_with_tokens(client, "twice@example.com")
    headers = auth_headers(tokens["access_token"])
    first = (await client.post("/channels/telegram/link-token", headers=headers)).json()

    second = (await client.post("/channels/telegram/link-token", headers=headers)).json()

    assert first["token"] != second["token"]
    invitations = await db_session.scalar(select(func.count()).select_from(TelegramAccount))
    assert invitations == 1
    assert (await link_telegram_chat(db_session, token=first["token"], chat_id=1)).ok is False


# ──────────────────────────── список каналів ────────────────────────────


async def test_channels_are_empty_until_telegram_is_linked(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "empty@example.com")

    response = await client.get("/channels", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 200
    assert response.json() == []


async def test_linked_channel_shows_chat_and_username(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    tokens = await create_user_with_tokens(client, "linked@example.com")
    headers = auth_headers(tokens["access_token"])
    await connect_telegram(client, db_session, headers, chat_id=555001)

    response = await client.get("/channels", headers=headers)

    assert response.status_code == 200
    channel = response.json()[0]
    assert channel["type"] == "telegram"
    assert channel["is_active"] is True
    assert channel["telegram_chat_id"] == 555001
    assert channel["telegram_username"] == "vlad"
    assert channel["linked_at"] is not None


async def test_channels_of_other_users_are_invisible(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    owner = await create_user_with_tokens(client, "owner@example.com")
    await connect_telegram(client, db_session, auth_headers(owner["access_token"]), chat_id=555002)
    await register_user(client, "stranger@example.com")
    stranger = await create_user_with_tokens(client, "stranger2@example.com")

    response = await client.get("/channels", headers=auth_headers(stranger["access_token"]))

    assert response.status_code == 200
    assert response.json() == []


# ──────────────────────────── тестове повідомлення ────────────────────────────


async def test_test_message_reaches_the_chat(
    client: AsyncClient, db_session: AsyncSession, telegram: FakeTransport
) -> None:
    tokens = await create_user_with_tokens(client, "test-msg@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555003)

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"delivered": True, "message": "Тестове повідомлення надіслано"}
    assert telegram.chats == [555003]
    assert settings.brand_name in telegram.sent[0].text


async def test_test_message_on_a_foreign_channel_is_404(
    client: AsyncClient, db_session: AsyncSession, telegram: FakeTransport
) -> None:
    """Чужий канал — 404, як і неіснуючий, і жодного повідомлення в чат."""
    owner = await create_user_with_tokens(client, "victim@example.com")
    channel_id = await connect_telegram(
        client, db_session, auth_headers(owner["access_token"]), chat_id=555004
    )
    attacker = await create_user_with_tokens(client, "attacker@example.com")

    response = await client.post(
        f"/channels/{channel_id}/test", headers=auth_headers(attacker["access_token"])
    )

    assert response.status_code == 404
    assert error_code(response) == "channel_not_found"
    assert telegram.sent == []


async def test_test_message_without_bot_token_is_503(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Токена в тестовому оточенні немає — і це має бути видно клієнту словами."""
    tokens = await create_user_with_tokens(client, "notoken@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555005)

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 503
    assert error_code(response) == "telegram_not_configured"


async def test_blocked_bot_deactivates_the_channel(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """403 від Telegram — не тимчасова помилка: канал вимикається одразу."""
    tokens = await create_user_with_tokens(client, "blocked@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555006)
    app.dependency_overrides[get_telegram_transport] = lambda: FakeTransport(
        always=TelegramBlockedError("bot was blocked by the user")
    )

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "telegram_blocked"
    channels = (await client.get("/channels", headers=headers)).json()
    assert channels[0]["is_active"] is False
    app.dependency_overrides.pop(get_telegram_transport, None)


async def test_failed_send_is_502(client: AsyncClient, db_session: AsyncSession) -> None:
    """Мережа лежить — це 502, і канал при цьому не чіпаємо."""
    tokens = await create_user_with_tokens(client, "flaky@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555007)
    app.dependency_overrides[get_telegram_transport] = lambda: FakeTransport(
        always=TelegramTemporaryError("connection reset")
    )

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 502
    assert error_code(response) == "telegram_send_failed"
    channels = (await client.get("/channels", headers=headers)).json()
    assert channels[0]["is_active"] is True
    app.dependency_overrides.pop(get_telegram_transport, None)


async def test_successful_test_switches_the_channel_back_on(
    client: AsyncClient, db_session: AsyncSession, telegram: FakeTransport
) -> None:
    """Користувач розблокував бота — перевірка має повернути канал у стрій."""
    tokens = await create_user_with_tokens(client, "unblocked@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555008)
    channel = await db_session.get(NotificationChannel, channel_id)
    assert channel is not None
    channel.is_active = False
    await db_session.commit()

    response = await client.post(f"/channels/{channel_id}/test", headers=headers)

    assert response.status_code == 200, response.text
    assert (await client.get("/channels", headers=headers)).json()[0]["is_active"] is True


# ─────────────────────────────── від'єднання ───────────────────────────────


async def test_disconnect_removes_channel_and_forgets_the_chat(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Разом з каналом зникає й `telegram_accounts` — інакше чат не перепривʼязати."""
    tokens = await create_user_with_tokens(client, "bye@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555009)

    response = await client.delete(f"/channels/{channel_id}", headers=headers)

    assert response.status_code == 204
    assert (await client.get("/channels", headers=headers)).json() == []
    assert await db_session.scalar(select(func.count()).select_from(TelegramAccount)) == 0


async def test_disconnect_keeps_the_delivery_history(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Історія доставок переживає від'єднання — інакше після повторної
    прив'язки користувач отримав би всі старі оголошення ще раз."""
    tokens = await create_user_with_tokens(client, "history@example.com")
    headers = auth_headers(tokens["access_token"])
    channel_id = await connect_telegram(client, db_session, headers, chat_id=555011)
    user_id = int((await client.get("/me", headers=headers)).json()["id"])
    listing = Listing(olx_id=777777, url="https://olx.ua/x", title="iPhone")
    instance = Filter(user_id=user_id, name="фільтр", params={"query": "iphone"})
    db_session.add_all([listing, instance])
    await db_session.flush()
    notification = Notification(
        user_id=user_id,
        filter_id=instance.id,
        listing_id=listing.id,
        delivery_status=DeliveryStatus.SENT,
    )
    db_session.add(notification)
    await db_session.flush()
    db_session.add(
        NotificationDelivery(
            notification_id=notification.id,
            channel_id=channel_id,
            channel_type=ChannelType.TELEGRAM,
            status=DeliveryStatus.SENT,
        )
    )
    await db_session.commit()

    assert (await client.delete(f"/channels/{channel_id}", headers=headers)).status_code == 204

    notification = (await db_session.scalars(select(Notification))).one()
    assert notification.delivery_status is DeliveryStatus.SENT
    # `channel_id` доставки — ON DELETE SET NULL, сам рядок лишається, а `чим
    # доставили` переживає від'єднання окремою колонкою (docs/schema.md).
    delivery = (await db_session.scalars(select(NotificationDelivery))).one()
    assert delivery.channel_id is None
    assert delivery.channel_type is ChannelType.TELEGRAM
    assert delivery.status is DeliveryStatus.SENT


async def test_disconnect_of_a_foreign_channel_is_404(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    owner = await create_user_with_tokens(client, "keep@example.com")
    owner_headers = auth_headers(owner["access_token"])
    channel_id = await connect_telegram(client, db_session, owner_headers, chat_id=555010)
    attacker = await create_user_with_tokens(client, "thief@example.com")

    response = await client.delete(
        f"/channels/{channel_id}", headers=auth_headers(attacker["access_token"])
    )

    assert response.status_code == 404
    assert error_code(response) == "channel_not_found"
    assert len((await client.get("/channels", headers=owner_headers)).json()) == 1


async def test_disconnect_of_a_missing_channel_is_404(client: AsyncClient) -> None:
    tokens = await create_user_with_tokens(client, "ghost@example.com")

    response = await client.delete("/channels/999999", headers=auth_headers(tokens["access_token"]))

    assert response.status_code == 404
    assert error_code(response) == "channel_not_found"
