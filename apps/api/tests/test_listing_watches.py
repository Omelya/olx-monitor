"""Схема стеження за окремим оголошенням: інваріанти, які тримає сама БД.

Логіки стеження ще немає — сервіс і прохід воркера пише наступна хвиля. Тому
тут перевіряється рівно те, що вже існує й що логіка потім використовуватиме як
даність.

🔴 **Головне — подвійна ідемпотентність.** Захист від повторних сповіщень у
`notifications` тримається не на дисципліні коду, а на унікальному індексі:
рядок створюється `pending` **до** відправки, і конфлікт означає «про це вже
сповіщали». Відколи `filter_id` став nullable, одного індексу мало: у
складеному UNIQUE NULL не конфліктує сам із собою, тож події стеження без
власного індексу втратили б захист повністю й **мовчки** — перший же повторний
прохід воркера почав би слати дублі. Індексів тепер два, обидва часткові, і
нижче доводиться, що працює кожен і що вони не заважають один одному.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Filter,
    Listing,
    ListingWatch,
    Notification,
    NotificationType,
    User,
    WatchStatus,
)
from tests.delivery_helpers import make_filter, make_listing, make_user


async def make_watch(
    session: AsyncSession, user: User, listing: Listing, **overrides: Any
) -> ListingWatch:
    watch = ListingWatch(user_id=user.id, listing_id=listing.id, **overrides)
    session.add(watch)
    await session.commit()
    return watch


async def _insert_watch_event(
    session: AsyncSession,
    watch: ListingWatch,
    *,
    event_key: str,
    type_: NotificationType = NotificationType.PRICE_CHANGE,
) -> list[int]:
    """Вставити подію стеження рівно так, як це робитиме воркер.

    `ON CONFLICT DO NOTHING` з `index_where` — обов'язково: індекс частковий, і
    без повторення його умови PostgreSQL не впізнає індекс узагалі.
    """
    statement = (
        pg_insert(Notification)
        .values(
            [
                {
                    "user_id": watch.user_id,
                    "watch_id": watch.id,
                    "listing_id": watch.listing_id,
                    "type": type_,
                    "event_key": event_key,
                }
            ]
        )
        .on_conflict_do_nothing(
            index_elements=[
                Notification.watch_id,
                Notification.listing_id,
                Notification.type,
                Notification.event_key,
            ],
            index_where=Notification.watch_id.isnot(None),
        )
        .returning(Notification.id)
    )
    async with session.begin_nested():
        return list(await session.scalars(statement))


async def _count(session: AsyncSession, table: str, row_id: int) -> int:
    """Чи є рядок у таблиці — повз ORM.

    Ім'я таблиці підставляється текстом (параметри в цій позиції неможливі);
    значення береться з констант тесту, не з вводу.
    """
    return await session.scalar(  # type: ignore[no-any-return]
        text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": row_id}
    )


# ───────────────────────────── ідемпотентність ─────────────────────────────


async def test_repeated_watch_event_creates_one_row(db_session: AsyncSession) -> None:
    """Дві спроби створити ту саму подію стеження дають один рядок.

    Це той самий рубіж, що й у фільтрів, і саме він зникає мовчки, якщо
    часткового індексу за `watch_id` немає: NULL у `filter_id` не конфліктує
    сам із собою, тож `uq_notifications_event` події стеження не накриває.
    """
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_100)
    watch = await make_watch(db_session, user, listing)

    first = await _insert_watch_event(db_session, watch, event_key="25000.00→23000.00 UAH")
    second = await _insert_watch_event(db_session, watch, event_key="25000.00→23000.00 UAH")

    assert len(first) == 1, "перша спроба має створити подію"
    assert second == [], "друга — не створити нічого"

    rows = await db_session.scalar(
        select(func.count()).select_from(Notification).where(Notification.watch_id == watch.id)
    )
    assert rows == 1


async def test_watch_events_differ_by_event_key(db_session: AsyncSession) -> None:
    """Різні зміни ціни — різні події: ключ розрізняє їх, а не глушить."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_101)
    watch = await make_watch(db_session, user, listing)

    await _insert_watch_event(db_session, watch, event_key="25000.00→23000.00 UAH")
    await _insert_watch_event(db_session, watch, event_key="23000.00→21000.00 UAH")
    # Той самий ключ, але інший тип події — теж окремий рядок.
    await _insert_watch_event(
        db_session, watch, event_key="", type_=NotificationType.CONTENT_CHANGE
    )

    rows = await db_session.scalar(
        select(func.count()).select_from(Notification).where(Notification.watch_id == watch.id)
    )
    assert rows == 3


async def test_two_watches_on_one_listing_notify_independently(
    db_session: AsyncSession,
) -> None:
    """Оголошення спільне, стеження — ні: подія однієї людини не глушить чужу.

    Ключ ідемпотентності починається з `watch_id` саме тому: без нього двоє
    людей, що стежать за одним оголошенням, ділили б один рядок, і другий не
    отримав би нічого.
    """
    listing = await make_listing(db_session, olx_id=900_102)
    first_user = await make_user(db_session, "first@example.com")
    second_user = await make_user(db_session, "second@example.com")
    first_watch = await make_watch(db_session, first_user, listing)
    second_watch = await make_watch(db_session, second_user, listing)

    key = "25000.00→23000.00 UAH"
    assert len(await _insert_watch_event(db_session, first_watch, event_key=key)) == 1
    assert len(await _insert_watch_event(db_session, second_watch, event_key=key)) == 1

    rows = await db_session.scalar(
        select(func.count()).select_from(Notification).where(Notification.listing_id == listing.id)
    )
    assert rows == 2


async def test_filter_idempotency_survives_partial_index(db_session: AsyncSession) -> None:
    """Рубіж фільтрів не постраждав: він просто переїхав у частковий індекс.

    Тест тут, а не в `test_polling.py`, бо ламає його саме ця зміна схеми:
    після того як `uq_notifications_event` став частковим, `ON CONFLICT` без
    `index_where` перестає знаходити індекс.
    """
    user = await make_user(db_session, "owner@example.com")
    listing = await make_listing(db_session, olx_id=900_103)
    instance = await make_filter(db_session, user)

    async def insert() -> list[int]:
        statement = (
            pg_insert(Notification)
            .values(
                [
                    {
                        "user_id": user.id,
                        "filter_id": instance.id,
                        "listing_id": listing.id,
                        "type": NotificationType.NEW_LISTING,
                        "event_key": "",
                    }
                ]
            )
            .on_conflict_do_nothing(
                index_elements=[
                    Notification.filter_id,
                    Notification.listing_id,
                    Notification.type,
                    Notification.event_key,
                ],
                index_where=Notification.filter_id.isnot(None),
            )
            .returning(Notification.id)
        )
        async with db_session.begin_nested():
            return list(await db_session.scalars(statement))

    assert len(await insert()) == 1
    assert await insert() == []


# ─────────────────────────── інваріанти джерела ───────────────────────────


@pytest.mark.parametrize(
    ("filter_id_set", "watch_id_set"),
    [(False, False), (True, True)],
    ids=["жодного джерела", "два джерела одразу"],
)
async def test_notification_requires_exactly_one_source(
    db_session: AsyncSession, filter_id_set: bool, watch_id_set: bool
) -> None:
    """Подія без джерела або з двома джерелами в базу не потрапляє."""
    user = await make_user(db_session, "owner@example.com")
    listing = await make_listing(db_session, olx_id=900_104)
    instance: Filter | None = await make_filter(db_session, user) if filter_id_set else None
    watch = await make_watch(db_session, user, listing) if watch_id_set else None

    db_session.add(
        Notification(
            user_id=user.id,
            filter_id=instance.id if instance else None,
            watch_id=watch.id if watch else None,
            listing_id=listing.id,
            type=NotificationType.PRICE_CHANGE,
            event_key="",
        )
    )
    with pytest.raises(IntegrityError, match="exactly_one_source"):
        await db_session.flush()


# ─────────────────────────── інваріанти стеження ───────────────────────────


async def test_one_watch_per_user_and_listing(db_session: AsyncSession) -> None:
    """Друга спроба стежити за тим самим оголошенням — конфлікт, не другий рядок."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_105)
    await make_watch(db_session, user, listing)

    db_session.add(ListingWatch(user_id=user.id, listing_id=listing.id))
    with pytest.raises(IntegrityError, match="uq_listing_watches_user_listing"):
        await db_session.flush()


async def test_watch_must_notify_about_something(db_session: AsyncSession) -> None:
    """Стеження з усіма знятими прапорцями — це витрачені запити й мовчання."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_106)

    db_session.add(
        ListingWatch(
            user_id=user.id,
            listing_id=listing.id,
            notify_price=False,
            notify_content=False,
            notify_removed=False,
        )
    )
    with pytest.raises(IntegrityError, match="at_least_one_notify"):
        await db_session.flush()


async def test_watch_interval_must_be_positive(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_107)

    db_session.add(ListingWatch(user_id=user.id, listing_id=listing.id, check_interval_seconds=0))
    with pytest.raises(IntegrityError, match="check_interval_positive"):
        await db_session.flush()


async def test_watch_defaults(db_session: AsyncSession) -> None:
    """Дефолти проставляє БД: активне, сповіщає про все, ще не перевірялося."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_108)
    watch = await make_watch(db_session, user, listing)
    await db_session.refresh(watch)

    assert watch.status is WatchStatus.ACTIVE
    assert watch.is_active is True
    assert (watch.notify_price, watch.notify_content, watch.notify_removed) == (True, True, True)
    assert watch.check_interval_seconds > 0
    assert watch.last_checked_at is None
    assert watch.removed_at is None


async def test_new_notification_types_are_accepted(db_session: AsyncSession) -> None:
    """Усі чотири нові значення `notification_type` існують у типі БД.

    Перевірка не декоративна: значення додаються `ALTER TYPE ... ADD VALUE`, і
    саме на цьому кроці міграція має звичку падати або тихо не доїжджати.
    """
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_109)
    watch = await make_watch(db_session, user, listing)

    watch_types = (
        NotificationType.PRICE_CHANGE,
        NotificationType.CONTENT_CHANGE,
        NotificationType.LISTING_REMOVED,
        NotificationType.LISTING_RESTORED,
    )
    for type_ in watch_types:
        await _insert_watch_event(db_session, watch, event_key="", type_=type_)

    stored = set(
        await db_session.scalars(select(Notification.type).where(Notification.watch_id == watch.id))
    )
    assert stored == set(watch_types)


async def test_watch_status_rejects_unknown_value(db_session: AsyncSession) -> None:
    """`watch_status` — нативний enum, тож сміття в колонку не покласти."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_110)
    watch = await make_watch(db_session, user, listing)

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE listing_watches SET status = 'removed' WHERE id = :id"),
                {"id": watch.id},
            )


# ─────────────────────────────── каскади ───────────────────────────────


async def test_deleting_user_removes_watches_but_keeps_listing(
    db_session: AsyncSession,
) -> None:
    """Видалення людини забирає її стеження; оголошення спільне й лишається."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_111)
    watch = await make_watch(db_session, user, listing)
    await _insert_watch_event(db_session, watch, event_key="25000.00→23000.00 UAH")

    watch_id, listing_id = watch.id, listing.id
    await db_session.delete(user)
    await db_session.flush()

    # Рахуємо запитом, а не `session.get`: рядки прибрав каскад у БД, а не ORM,
    # тож в identity map об'єкти лишилися б живими й перевірка нічого не
    # довела б.
    assert await _count(db_session, "listing_watches", watch_id) == 0
    assert await _count(db_session, "listings", listing_id) == 1
    events = await db_session.scalar(
        text("SELECT count(*) FROM notifications WHERE watch_id = :id"), {"id": watch_id}
    )
    assert events == 0


async def test_deleting_watch_removes_its_notifications_only(
    db_session: AsyncSession,
) -> None:
    """Видалення стеження забирає його події — і не чіпає подій фільтра."""
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_112)
    instance = await make_filter(db_session, user)
    watch = await make_watch(db_session, user, listing)

    db_session.add(
        Notification(
            user_id=user.id,
            filter_id=instance.id,
            listing_id=listing.id,
            type=NotificationType.NEW_LISTING,
            event_key="",
        )
    )
    await db_session.flush()
    await _insert_watch_event(db_session, watch, event_key="25000.00→23000.00 UAH")

    await db_session.delete(watch)
    await db_session.flush()

    remaining = list(
        await db_session.scalars(
            text("SELECT filter_id FROM notifications WHERE listing_id = :id"),
            {"id": listing.id},
        )
    )
    assert remaining == [instance.id]


async def test_gone_watch_keeps_removed_at_for_grace_period(
    db_session: AsyncSession,
) -> None:
    """`gone` — це «зникло ось тоді», і мітка потрібна саме для відліку 24 годин.

    Логіки переходу ще немає; тут доводиться, що схема її дозволяє: стан і
    мітка живуть поруч, а фінальний `deleted` мітку не стирає.
    """
    user = await make_user(db_session, "watcher@example.com")
    listing = await make_listing(db_session, olx_id=900_113)
    watch = await make_watch(db_session, user, listing)

    removed_at = datetime.now(UTC) - timedelta(hours=25)
    watch.status = WatchStatus.GONE
    watch.removed_at = removed_at
    await db_session.flush()

    watch.status = WatchStatus.DELETED
    await db_session.flush()
    await db_session.refresh(watch)

    assert watch.status is WatchStatus.DELETED
    assert watch.removed_at == removed_at
