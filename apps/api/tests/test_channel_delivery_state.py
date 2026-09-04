"""`GET /channels` → `last_delivery`: чим скінчилася остання спроба доставки.

Питання, на яке має відповідати поле, одне: **«мій приймач живий?»**. Тому
твердження файлу теж про це:

* щойно підключений канал дає `null`, а не помилку й не «нульову доставку» —
  «ще нічого не слали» це не поломка;
* успішна доставка видно з `status = "sent"` і `sent_at`;
* невдала — з `status = "failed"` і машиночитного `failure`, а `sent_at`
  лишається `null`, тому «коли» бере на себе `attempted_at`;
* «остання» береться за `id`, а не за `created_at`: пачку доставок створює один
  `INSERT`, і мітка часу в неї спільна;
* тексту помилки в полі немає — рівно те саме рішення, що й у
  `NotificationDeliveryRead` (сира відповідь чужого сервісу назовні не йде);
* канали чужого користувача сюди не протікають.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChannelType, DeliveryFailure, DeliveryStatus, User
from tests.conftest import auth_headers, create_user_with_tokens
from tests.delivery_helpers import (
    make_channel,
    make_delivery,
    make_email_channel,
    make_filter,
    make_listing,
    make_notification,
)


async def user_with_headers(
    client: AsyncClient, db_session: AsyncSession, email: str
) -> tuple[User, dict[str, str]]:
    """Користувач у базі + заголовки його сесії.

    `GET /me` — щоб дістати саме той рядок, який бачить застосунок: `db_session`
    у тестах той самий, що й у залежностях, тож комміти видно одразу.
    """
    tokens = await create_user_with_tokens(client, email)
    headers = auth_headers(tokens["access_token"])
    response = await client.get("/me", headers=headers)
    user = await db_session.get(User, int(response.json()["id"]))
    assert user is not None
    return user, headers


async def channel_of(client: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get("/channels", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body) == 1, body
    return cast(dict[str, Any], body[0])


async def test_fresh_channel_has_no_delivery_state(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Щойно підключений канал: `null`, а не 500 і не вигаданий «нульовий» стан.

    Саме цей випадок фронт показав би як помилку, якби маршрут падав або
    віддавав напівпорожній об'єкт.
    """
    user, headers = await user_with_headers(client, db_session, "fresh@example.com")
    await make_channel(db_session, user)

    assert (await channel_of(client, headers))["last_delivery"] is None


async def test_successful_delivery_is_visible(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, headers = await user_with_headers(client, db_session, "sent@example.com")
    channel = await make_channel(db_session, user)
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 7580001)
    notification = await make_notification(db_session, user, instance, listing)
    sent_at = datetime(2026, 8, 14, 9, 15, 2, tzinfo=UTC)
    await make_delivery(db_session, notification, channel=channel, sent_at=sent_at)

    state = (await channel_of(client, headers))["last_delivery"]

    assert state is not None
    assert state["status"] == DeliveryStatus.SENT.value
    assert state["failure"] is None
    assert state["sent_at"] is not None
    assert state["attempted_at"] is not None


async def test_failed_delivery_shows_reason_without_the_error_text(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Невдача: причина машиночитно, часу доставки немає, тексту помилки — теж.

    ⚠️ Друга половина твердження — вимога безпеки, а не стилю: у колонці
    `error` лежить сира відповідь чужого сервісу, і назовні вона стала б
    витоком подробиць нашої конфігурації.
    """
    user, headers = await user_with_headers(client, db_session, "failed@example.com")
    channel = await make_channel(db_session, user)
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 7580002)
    notification = await make_notification(db_session, user, instance, listing)
    await make_delivery(
        db_session,
        notification,
        channel=channel,
        status=DeliveryStatus.FAILED,
        failure=DeliveryFailure.SEND_FAILED,
        error="приймач не прийняв запит (503): upstream connect error",
    )

    state = (await channel_of(client, headers))["last_delivery"]

    assert state is not None
    assert state["status"] == DeliveryStatus.FAILED.value
    assert state["failure"] == DeliveryFailure.SEND_FAILED.value
    assert state["sent_at"] is None
    assert state["attempted_at"] is not None, "коли саме впало — має бути видно"
    assert "error" not in state
    assert "503" not in str(state)


async def test_the_newest_delivery_wins_even_with_one_timestamp(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Дві доставки з **однаковим** `created_at` — перемагає більший `id`.

    Так їх і створює диспетчер: пачка доставок їде одним `INSERT`, і мітка часу
    в неї спільна. Сортування за `created_at` лишало б вибір рядка планувальнику.
    """
    user, headers = await user_with_headers(client, db_session, "newest@example.com")
    channel = await make_channel(db_session, user)
    instance = await make_filter(db_session, user)
    created_at = datetime(2026, 8, 14, 9, 0, tzinfo=UTC)
    # Дві події про **різні** оголошення: `uq_notifications_event` не дає завести
    # дві однакові події на одну пару «фільтр × оголошення».
    older = await make_notification(
        db_session, user, instance, await make_listing(db_session, 7580003)
    )
    newer = await make_notification(
        db_session, user, instance, await make_listing(db_session, 7580006)
    )
    await make_delivery(
        db_session,
        older,
        channel=channel,
        status=DeliveryStatus.SENT,
        sent_at=created_at,
        created_at=created_at,
    )
    await make_delivery(
        db_session,
        newer,
        channel=channel,
        status=DeliveryStatus.FAILED,
        failure=DeliveryFailure.SEND_FAILED,
        created_at=created_at,
    )

    state = (await channel_of(client, headers))["last_delivery"]

    assert state is not None
    assert state["status"] == DeliveryStatus.FAILED.value


async def test_state_is_per_channel(client: AsyncClient, db_session: AsyncSession) -> None:
    """Два канали одного користувача — два різні стани, а не спільний останній."""
    user, headers = await user_with_headers(client, db_session, "two@example.com")
    telegram = await make_channel(db_session, user)
    email = await make_email_channel(db_session, user)
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 7580004)
    notification = await make_notification(db_session, user, instance, listing)
    await make_delivery(
        db_session, notification, channel=telegram, sent_at=datetime.now(UTC) - timedelta(hours=1)
    )
    await make_delivery(
        db_session,
        notification,
        channel=email,
        channel_type=ChannelType.EMAIL,
        status=DeliveryStatus.FAILED,
        failure=DeliveryFailure.SEND_FAILED,
    )

    response = await client.get("/channels", headers=headers)

    states = {item["type"]: item["last_delivery"] for item in response.json()}
    assert states["telegram"]["status"] == DeliveryStatus.SENT.value
    assert states["email"]["status"] == DeliveryStatus.FAILED.value


async def test_delivery_of_another_user_does_not_leak(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Чужа доставка не стає станом мого каналу — вибірка йде по моїх id."""
    stranger, _ = await user_with_headers(client, db_session, "stranger@example.com")
    stranger_channel = await make_channel(db_session, stranger, chat_id=999001)
    instance = await make_filter(db_session, stranger)
    listing = await make_listing(db_session, 7580005)
    notification = await make_notification(db_session, stranger, instance, listing)
    await make_delivery(
        db_session,
        notification,
        channel=stranger_channel,
        status=DeliveryStatus.FAILED,
        failure=DeliveryFailure.SEND_FAILED,
    )
    _, mine = await user_with_headers(client, db_session, "mine@example.com")
    me = await db_session.get(User, int((await client.get("/me", headers=mine)).json()["id"]))
    assert me is not None
    await make_channel(db_session, me, chat_id=999002)

    assert (await channel_of(client, mine))["last_delivery"] is None
