"""Стеження від краю до краю: HTTP → прохід → доставка → історія.

Цей набір існує рівно тому, що три задачі хвилі писалися паралельно й кожна
перевіряла свою третину: `tests/test_watches.py` — CRUD, `test_watch_checks.py`
— машину станів, `test_watch_event_facts.py` — тексти в каналах. **Стиків між
ними не бачив жоден із трьох**, а саме на стиках і ламається злиття: сервіс
міг би заводити стеження, якого не побачить вибірка проходу, а прохід —
складати подію з ключем, з якого доставка не збере повідомлення.

Тому тут навмисно **немає жодної заглушки між шарами**. Стеження заводиться
справжнім `POST /watches`, прохід робить справжній `WatchChecker` поверх тієї
самої бази, повідомлення складає справжня `NotificationDispatcher`, а
підсумок читається справжнім `GET /notifications`. Підставні лише два краї
світу: OLX (`FakeOfferApi` — транспорт, а не сервіс) і канал доставки
(`FakeChannelSender`).

Два наскрізні сценарії, по одному на кожну половину машини станів:

* **`price_change`** — продавець змінив ціну: подія з діфа, повідомлення з
  «Ціна впала» й обома цінами, рядок в історії з джерелом `watch`;
* **`listing_removed`** — оголошення зникло (410): перехід у `gone`,
  повідомлення «Оголошення знято» з обіцянкою перевіряти ще добу.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_watch_service
from app.channels import ChannelRegistry
from app.main import app
from app.models import (
    ChannelType,
    ListingWatch,
    Notification,
    NotificationChannel,
    NotificationType,
    User,
    WatchStatus,
)
from app.olx.links import encode_offer_id
from app.services.delivery import NotificationDispatcher
from app.services.watches import WatchChecker, WatchService
from tests.channel_fakes import FakeChannelSender
from tests.conftest import auth_headers, create_user_with_tokens
from tests.test_polling import offer_payload
from tests.test_tracking import FakeOfferApi

#: Оголошення, за яким стежимо в обох сценаріях.
OLX_ID = 930202706


def offer_url(olx_id: int = OLX_ID) -> str:
    """Публічне посилання — рівно те, що людина копіює з OLX."""
    return f"https://www.olx.ua/d/uk/obyavlenie/iphone-15-pro-ID{encode_offer_id(olx_id)}.html"


@pytest.fixture
def olx() -> FakeOfferApi:
    """Підставний OLX з одним живим оголошенням за 29 500 UAH."""
    api = FakeOfferApi()
    api.set_active(OLX_ID, offer_payload(OLX_ID, price=29500))
    return api


@pytest.fixture
async def watch_client(
    client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> AsyncIterator[AsyncClient]:
    """HTTP-клієнт, у якого `/watches/*` ходить у підставний OLX."""
    olx_client = olx.client()
    app.dependency_overrides[get_watch_service] = lambda: WatchService(db_session, olx_client)
    yield client
    await olx_client.aclose()
    app.dependency_overrides.pop(get_watch_service, None)


async def run_check(session: AsyncSession, olx: FakeOfferApi) -> None:
    """Один прохід перевірки — тим самим клієнтом, що й решта тестів проходу."""
    olx_client = olx.client()
    try:
        await WatchChecker(session, olx_client).run()
    finally:
        await olx_client.aclose()


async def make_channel(session: AsyncSession, user: User) -> NotificationChannel:
    """Канал доставки під `FakeChannelSender` — адреса лежить у `config`.

    Ключ саме `address`: рівно його читає `destination()` підставного каналу
    (`tests/channel_fakes.py`), і саме так канал заводять тести доставки.
    """
    channel = NotificationChannel(
        user_id=user.id,
        type=ChannelType.EMAIL,
        config={"address": "inbox@example.com"},
    )
    session.add(channel)
    await session.commit()
    return channel


async def deliver(session: AsyncSession) -> FakeChannelSender:
    """Одна доставка в підставний канал; повертає те, що він побачив."""
    sender = FakeChannelSender(ChannelType.EMAIL)
    await NotificationDispatcher(session, ChannelRegistry([sender])).run()
    return sender


async def due_again(session: AsyncSession, watch_id: int) -> None:
    """Зробити стеження знову простроченим, не чекаючи його періоду.

    Мітка часу, а не `sleep`: період за замовчуванням — година, і чекати його
    в тесті означало б не перевірити нічого.
    """
    watch = await session.get(ListingWatch, watch_id)
    assert watch is not None
    watch.last_checked_at = None
    await session.commit()


async def created_watch(
    watch_client: AsyncClient, headers: dict[str, str], **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {"url": offer_url()}
    payload.update(overrides)
    response = await watch_client.post("/watches", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


# ────────────────────────── ціна змінилася ──────────────────────────


async def test_price_change_travels_from_create_to_history(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """`POST /watches` → зміна ціни в OLX → прохід → канал → `GET /notifications`.

    Найсильніший доказ цілості злиття: жоден із трьох наборів хвилі не бачив
    цього ланцюга цілим. Ціна тут **падає** — так перевіряється ще й те, що
    `price_change` доносить до каналу обидві ціни, а не лише факт зміни.
    """
    email = "watch-flow-price@example.com"
    tokens = await create_user_with_tokens(watch_client, email)
    headers = auth_headers(tokens["access_token"])
    await make_channel(db_session, await _user_row(db_session, email))

    watch = await created_watch(watch_client, headers)
    assert watch["listing"]["price"] == "29500.00"

    # Продавець знизив ціну — рівно те, заради чого людина й стежить.
    olx.set_active(OLX_ID, offer_payload(OLX_ID, price=27800))
    await due_again(db_session, int(watch["id"]))
    await run_check(db_session, olx)

    event = await _single_event(db_session)
    assert event.type is NotificationType.PRICE_CHANGE
    assert event.watch_id == int(watch["id"])
    # Ключ події — той самий формат, що в `price_drop`: «було→стало ВАЛЮТА».
    assert event.event_key == "29500.00→27800.00 UAH"

    sender = await deliver(db_session)
    assert len(sender.sent) == 1
    sent = sender.sent[0]
    assert sent.event_type is NotificationType.PRICE_CHANGE
    assert sent.price_shift is not None
    assert sent.price_shift.was.amount == Decimal("29500.00")
    assert sent.price_shift.now.amount == Decimal("27800.00")
    assert not sent.price_shift.is_rise

    row = await _single_history_row(watch_client, headers)
    assert row["type"] == "price_change"
    assert row["source"]["kind"] == "watch"
    assert row["source"]["id"] == int(watch["id"])
    assert row["price_drop"]["was"] == "29500.00"
    assert row["price_drop"]["now"] == "27800.00"
    assert row["delivery_status"] == "sent"


# ────────────────────────── оголошення зняли ──────────────────────────


async def test_listing_removed_travels_from_create_to_history(
    watch_client: AsyncClient, db_session: AsyncSession, olx: FakeOfferApi
) -> None:
    """Те саме для 410: `gone`, подія `listing_removed`, «знято» в каналі.

    Друга половина машини станів, і саме та, якої немає в трекінгу: він
    знятого не перевіряє взагалі. Тому ланцюг «стеження → зняття → людина про
    це дізналася» більше нічим у сервісі не покривається.
    """
    email = "watch-flow-removed@example.com"
    tokens = await create_user_with_tokens(watch_client, email)
    headers = auth_headers(tokens["access_token"])
    await make_channel(db_session, await _user_row(db_session, email))

    watch = await created_watch(watch_client, headers)

    # Оголошення зникло: OLX віддає 410 з порожнім тілом (§7).
    olx.offers.pop(OLX_ID, None)
    olx.set_gone(OLX_ID)
    await due_again(db_session, int(watch["id"]))
    await run_check(db_session, olx)

    stored = await db_session.get(ListingWatch, int(watch["id"]))
    assert stored is not None
    await db_session.refresh(stored)
    assert stored.status is WatchStatus.GONE
    assert stored.removed_at is not None

    event = await _single_event(db_session)
    assert event.type is NotificationType.LISTING_REMOVED

    sender = await deliver(db_session)
    assert len(sender.sent) == 1
    assert sender.sent[0].event_type is NotificationType.LISTING_REMOVED

    row = await _single_history_row(watch_client, headers)
    assert row["type"] == "listing_removed"
    assert row["source"]["kind"] == "watch"
    # Ціни в події про зняття немає — віднімати нема чого.
    assert row["price_drop"] is None
    assert row["delivery_status"] == "sent"


# ──────────────────────────── допоміжне ────────────────────────────


async def _user_row(session: AsyncSession, email: str) -> User:
    """Рядок `users` для того, кого щойно зареєстрував HTTP-клієнт.

    Канал доставки чіпляється до рядка, а не до токена: відповідь логіну
    віддає лише токени, а `make_channel` потрібен сам користувач.
    """
    user = await session.scalar(select(User).where(User.email == email))
    assert user is not None
    return user


async def _single_event(session: AsyncSession) -> Notification:
    """Рівно одна подія в базі — і саме її ми й перевіряємо.

    «Рівно одна» тут не прискіпливість: другий рядок означав би, що прохід
    склав зайву подію, і мовчки взяти першу-ліпшу — це якраз спосіб такого не
    помітити.
    """
    events = list((await session.execute(select(Notification))).scalars())
    assert len(events) == 1, events
    return events[0]


async def _single_history_row(client: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    """Те, що бачить людина в «Історії», — через справжній ендпоінт."""
    response = await client.get("/notifications", headers=headers)
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["total"] == 1, page
    return dict(page["items"][0])
