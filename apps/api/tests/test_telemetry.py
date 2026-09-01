"""Звіт телеметрії: наскрізна затримка, її розклад, success-rate, порожні проходи.

Що тут доводиться:

- **перцентиль — це справді спостережене значення**, і ранг для нього рахується
  на папері, а не з самого коду: очікування в тестах виписані як «ceil(0.9·10) =
  дев'яте», щоб помилка в означенні не могла збігтися з помилкою в перевірці;
- **порожня вибірка — це `None`, а не нуль**: звіт на порожній базі має казати
  «немає даних», а не «нуль секунд»;
- **залишок — це віднімання, а не вимір**: він дорівнює наскрізній затримці
  мінус сума виміряних доданків, ніколи не від'ємний і зникає разом із походом,
  якого не знайшлося;
- **у наскрізну затримку потрапляють тільки `new_listing`**: подія «ціна впала»
  міряла б від `published_at` вік оголошення, а не нашу швидкість;
- **знаменник success-rate — усі проходи**, разом із тими, яких не було (лок,
  брак слота, бекоф), а знаменник порожніх проходів, навпаки, тільки успішні
  без сівби.

⚠️ Часові мітки скрізь виставлені явно. Тест живе в одній транзакції, а `now()`
у Postgres — це час її початку, тож `server_default` дав би всім рядкам той
самий момент і будь-яка різниця виявилася б нулем.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ChannelType,
    DeliveryStatus,
    Filter,
    Listing,
    Notification,
    NotificationChannel,
    NotificationDelivery,
    NotificationType,
    PollRun,
    PollRunStatus,
    User,
)
from app.services.telemetry import (
    LatencyRow,
    Percentiles,
    breakdown,
    by_channel,
    latency_rows,
    percentile,
    poll_stats,
    share,
)
from tests.delivery_helpers import make_filter, make_listing, make_notification, make_user

#: Вікно звіту в усіх тестах нижче — дефолтне.
WINDOW = timedelta(days=7)


# ─────────────────────────── перцентилі на папері ───────────────────────────


def test_percentile_takes_the_nearest_rank_from_the_sample() -> None:
    """Ранг — `ceil(share · n)`, нумерація з одиниці. Рахуємо в умі на десятці."""
    ordered = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]

    assert percentile(ordered, 0.50) == 50.0  # ceil(5.0) = 5 → п'яте
    assert percentile(ordered, 0.90) == 90.0  # ceil(9.0) = 9 → дев'яте
    assert percentile(ordered, 0.99) == 100.0  # ceil(9.9) = 10 → десяте
    assert percentile(ordered, 0.01) == 10.0  # ceil(0.1) = 1 → перше


def test_percentiles_never_invent_a_value_between_observations() -> None:
    """p50 з чотирьох — друге за зростанням, а не середнє другого й третього."""
    result = Percentiles.of([4.0, 1.0, 3.0, 2.0])

    # ceil(0.5·4) = 2 → друге; ceil(0.9·4) = 4 і ceil(0.99·4) = 4 → четверте.
    assert result == Percentiles(count=4, p50=2.0, p90=4.0, p99=4.0)


def test_percentiles_of_a_hundred_values_land_on_their_own_numbers() -> None:
    """Сотня 1…100: ранги збігаються зі значеннями, тому помилка була б видна."""
    result = Percentiles.of(float(value) for value in range(1, 101))

    assert result == Percentiles(count=100, p50=50.0, p90=90.0, p99=99.0)


def test_a_single_observation_is_every_percentile_at_once() -> None:
    """Одне значення: ceil(0.5·1) = ceil(0.99·1) = 1 — усі три ранги перші."""
    assert Percentiles.of([7.5]) == Percentiles(count=1, p50=7.5, p90=7.5, p99=7.5)


def test_an_empty_sample_has_no_percentiles_at_all() -> None:
    """Порожньо — `None`, бо «немає даних» і «нуль секунд» — різні відповіді."""
    assert Percentiles.of([]) is None
    assert share(0, 0) is None
    assert share(1, 4) == 0.25


# ─────────────────────── розклад затримки: арифметика ───────────────────────


def _row(**overrides: Any) -> LatencyRow:
    values: dict[str, Any] = {
        "channel": ChannelType.TELEGRAM,
        "end_to_end": 600.0,
        "delivery_queue": 10.0,
        "channel_send": 2.0,
        "pass_duration": 3.0,
        "scheduler_lag": 5.0,
        "interval": 300.0,
    }
    values.update(overrides)
    return LatencyRow(**values)


def test_residual_is_exactly_what_the_measurements_do_not_explain() -> None:
    """3 + 5 + 10 + 2 = 20 виміряно; 600 − 20 = 580 не пояснено нічим."""
    row = _row()

    assert row.measured == 20.0
    assert row.residual == 580.0
    # Очікування свого слота — це 0…300 с, тож понад 280 с точно припадає на
    # індексацію OLX: іншого доданка, яким це пояснити, не лишилося.
    assert row.olx_indexing_floor == 280.0


def test_a_residual_smaller_than_the_interval_says_nothing_about_olx() -> None:
    """Залишок цілком вкладається в очікування слота — нижня межа нульова."""
    row = _row(end_to_end=200.0)

    assert row.residual == 180.0
    assert row.olx_indexing_floor == 0.0


def test_a_negative_residual_is_clamped_to_zero() -> None:
    """Оголошення опублікували вже під час походу — від'ємна складова була б шумом."""
    row = _row(end_to_end=1.0)

    assert row.residual == 0.0
    assert row.olx_indexing_floor == 0.0


def test_a_delivery_without_its_poll_run_has_no_breakdown() -> None:
    """Похід не знайшовся — розкладати нічого, але наскрізна затримка лишається."""
    row = _row(pass_duration=None, scheduler_lag=None, interval=None)

    assert row.measured is None
    assert row.residual is None
    assert row.olx_indexing_floor is None
    assert row.end_to_end == 600.0


def test_breakdown_keeps_only_the_components_it_actually_has() -> None:
    """Рядок без походу дає доданки доставки й не дає доданків проходу."""
    parts = breakdown([_row(pass_duration=None, scheduler_lag=None, interval=None)])

    assert set(parts) == {"delivery_queue", "channel_send"}
    assert parts["delivery_queue"] == Percentiles(count=1, p50=10.0, p90=10.0, p99=10.0)


# ──────────────────────────── затримка з бази ────────────────────────────


async def make_delivery(
    session: AsyncSession,
    notification: Notification,
    *,
    channel: NotificationChannel | None = None,
    channel_type: ChannelType = ChannelType.TELEGRAM,
    status: DeliveryStatus = DeliveryStatus.SENT,
    **overrides: Any,
) -> NotificationDelivery:
    """Рядок доставки з явними мітками часу — заради різниць, які їх віднімають."""
    values: dict[str, Any] = {
        "notification_id": notification.id,
        "channel_id": None if channel is None else channel.id,
        "channel_type": channel_type,
        "status": status,
    }
    values.update(overrides)
    delivery = NotificationDelivery(**values)
    session.add(delivery)
    await session.commit()
    return delivery


async def make_run(
    session: AsyncSession,
    instance: Filter,
    *,
    started_at: datetime,
    duration_ms: int = 0,
    interval_seconds: int = 0,
    status: PollRunStatus = PollRunStatus.OK,
    **overrides: Any,
) -> PollRun:
    values: dict[str, Any] = {
        "filter_id": instance.id,
        "status": status,
        "started_at": started_at,
        "finished_at": started_at + timedelta(milliseconds=duration_ms),
        "duration_ms": duration_ms,
        "interval_seconds": interval_seconds,
    }
    values.update(overrides)
    run = PollRun(**values)
    session.add(run)
    await session.commit()
    return run


async def one_delivered_listing(
    session: AsyncSession, now: datetime
) -> tuple[User, Filter, Listing, Notification]:
    """Сценарій із рівними числами, які потім віднімаються в тестах.

    Хронологія від `now` назад: продавець опублікував за 1200 с; попередній
    прохід фільтра був за 600 с; той, що знайшов оголошення, почався за 300 с і
    тривав 4 с; подія створена за 298 с; доставку взяли в роботу за 288 с.
    Період фільтра на момент проходу — 240 с.
    """
    user = await make_user(session, "telemetry@example.com")
    instance = await make_filter(session, user)
    listing = await make_listing(session, 900_001, published_at=now - timedelta(seconds=1200))
    await make_run(session, instance, started_at=now - timedelta(seconds=600))
    await make_run(
        session,
        instance,
        started_at=now - timedelta(seconds=300),
        duration_ms=4_000,
        interval_seconds=240,
    )
    notification = await make_notification(
        session, user, instance, listing, created_at=now - timedelta(seconds=298)
    )
    return user, instance, listing, notification


async def test_end_to_end_latency_is_reported_per_channel(db_session: AsyncSession) -> None:
    """Одне оголошення, два канали — дві різні наскрізні затримки."""
    now = datetime.now(UTC)
    _, _, _, notification = await one_delivered_listing(db_session, now)
    await make_delivery(
        db_session,
        notification,
        channel_type=ChannelType.TELEGRAM,
        created_at=now - timedelta(seconds=288),
        sent_at=now - timedelta(seconds=286),
    )
    await make_delivery(
        db_session,
        notification,
        channel_type=ChannelType.EMAIL,
        created_at=now - timedelta(seconds=288),
        sent_at=now - timedelta(seconds=188),
    )

    channels = by_channel(await latency_rows(db_session, since=now - WINDOW))

    # 1200 − 286 = 914 с у Telegram; 1200 − 188 = 1012 с у пошті, яка тримає
    # темп 5 с на адресу. Саме тому канали не зводяться в одну медіану.
    assert channels[ChannelType.TELEGRAM] == Percentiles(count=1, p50=914.0, p90=914.0, p99=914.0)
    assert channels[ChannelType.EMAIL] == Percentiles(count=1, p50=1012.0, p90=1012.0, p99=1012.0)


async def test_latency_splits_into_the_five_components(db_session: AsyncSession) -> None:
    """Розклад: черга планувальника, похід, черга доставки, відправка — і залишок."""
    now = datetime.now(UTC)
    _, _, _, notification = await one_delivered_listing(db_session, now)
    await make_delivery(
        db_session,
        notification,
        created_at=now - timedelta(seconds=288),
        sent_at=now - timedelta(seconds=286),
    )

    row = (await latency_rows(db_session, since=now - WINDOW))[0]

    assert row.pass_duration == 4.0  # duration_ms = 4000
    assert row.scheduler_lag == 60.0  # ритм 600 → 300 = 300 с проти періоду 240
    assert row.interval == 240.0  # стеля очікування свого слота
    assert row.delivery_queue == 10.0  # 298 → 288
    assert row.channel_send == 2.0  # 288 → 286
    assert row.measured == 76.0  # 4 + 60 + 10 + 2
    assert row.residual == 838.0  # 914 − 76
    assert row.olx_indexing_floor == 598.0  # 838 − 240


async def test_the_residual_belongs_to_the_listing_not_to_the_channel(
    db_session: AsyncSession,
) -> None:
    """Повільна пошта роздуває наскрізну затримку, але не залишок: він той самий."""
    now = datetime.now(UTC)
    _, _, _, notification = await one_delivered_listing(db_session, now)
    await make_delivery(
        db_session,
        notification,
        channel_type=ChannelType.TELEGRAM,
        created_at=now - timedelta(seconds=288),
        sent_at=now - timedelta(seconds=286),
    )
    await make_delivery(
        db_session,
        notification,
        channel_type=ChannelType.EMAIL,
        created_at=now - timedelta(seconds=288),
        sent_at=now - timedelta(seconds=188),
    )

    parts = breakdown(await latency_rows(db_session, since=now - WINDOW))

    assert parts["residual"] == Percentiles(count=2, p50=838.0, p90=838.0, p99=838.0)
    # ceil(0.5·2) = 1 → перше, ceil(0.9·2) = 2 → друге.
    assert parts["channel_send"] == Percentiles(count=2, p50=2.0, p90=100.0, p99=100.0)


async def test_a_delivery_without_a_poll_run_still_counts_end_to_end(
    db_session: AsyncSession,
) -> None:
    """Слід проходу міг не записатися або застаріти — затримку це не скасовує."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "no-runs@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 900_002, published_at=now - timedelta(seconds=500))
    notification = await make_notification(
        db_session, user, instance, listing, created_at=now - timedelta(seconds=200)
    )
    await make_delivery(
        db_session,
        notification,
        created_at=now - timedelta(seconds=190),
        sent_at=now - timedelta(seconds=188),
    )

    rows = await latency_rows(db_session, since=now - WINDOW)

    assert len(rows) == 1
    assert rows[0].end_to_end == 312.0
    assert rows[0].measured is None
    assert rows[0].residual is None


async def test_price_drop_events_do_not_pollute_the_latency(db_session: AsyncSession) -> None:
    """Від `published_at` до знижки минають дні — це вік оголошення, а не наша швидкість."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "price-drop@example.com")
    instance = await make_filter(db_session, user)
    listing = await make_listing(db_session, 900_003, published_at=now - timedelta(days=30))
    notification = await make_notification(
        db_session,
        user,
        instance,
        listing,
        type=NotificationType.PRICE_DROP,
        event_key="24000.00",
        created_at=now - timedelta(seconds=100),
    )
    await make_delivery(
        db_session,
        notification,
        created_at=now - timedelta(seconds=90),
        sent_at=now - timedelta(seconds=88),
    )

    assert await latency_rows(db_session, since=now - WINDOW) == []


async def test_only_delivered_events_with_a_publication_time_are_counted(
    db_session: AsyncSession,
) -> None:
    """Недоставлене й оголошення без `created_time` з OLX у вибірку не входять."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "partial@example.com")
    instance = await make_filter(db_session, user)
    pending_listing = await make_listing(
        db_session, 900_004, published_at=now - timedelta(seconds=500)
    )
    undated_listing = await make_listing(db_session, 900_005, published_at=None)

    pending = await make_notification(
        db_session, user, instance, pending_listing, created_at=now - timedelta(seconds=200)
    )
    await make_delivery(
        db_session,
        pending,
        status=DeliveryStatus.PENDING,
        created_at=now - timedelta(seconds=190),
        sent_at=None,
    )
    undated = await make_notification(
        db_session, user, instance, undated_listing, created_at=now - timedelta(seconds=200)
    )
    await make_delivery(
        db_session,
        undated,
        created_at=now - timedelta(seconds=190),
        sent_at=now - timedelta(seconds=188),
    )

    assert await latency_rows(db_session, since=now - WINDOW) == []


async def test_the_window_and_the_filter_narrow_the_sample(db_session: AsyncSession) -> None:
    """`--days` відрізає старе, `--filter-id` — чуже."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "window@example.com")
    mine = await make_filter(db_session, user, name="мій")
    other = await make_filter(db_session, user, name="чужий")

    for index, (instance, age) in enumerate(
        ((mine, timedelta(seconds=100)), (mine, timedelta(days=9)), (other, timedelta(seconds=100)))
    ):
        listing = await make_listing(
            db_session, 900_010 + index, published_at=now - age - timedelta(seconds=300)
        )
        notification = await make_notification(
            db_session, user, instance, listing, created_at=now - age - timedelta(seconds=10)
        )
        await make_delivery(db_session, notification, created_at=now - age, sent_at=now - age)

    everything = await latency_rows(db_session, since=now - WINDOW)
    only_mine = await latency_rows(db_session, since=now - WINDOW, filter_id=mine.id)

    assert len(everything) == 2  # дев'ятиденна доставка не в семиденному вікні
    assert len(only_mine) == 1


async def test_an_empty_database_yields_no_latency_at_all(db_session: AsyncSession) -> None:
    """Головна вимога до звіту: на порожній базі він не падає, а мовчить."""
    now = datetime.now(UTC)

    rows = await latency_rows(db_session, since=now - WINDOW)

    assert rows == []
    assert by_channel(rows) == {}
    assert breakdown(rows) == {}


# ─────────────────────── success-rate і порожні проходи ───────────────────────


async def test_success_rate_counts_the_passes_that_never_happened(
    db_session: AsyncSession,
) -> None:
    """Знаменник — усі сліди: інакше фільтр на бекофі мовчки покращував би картину."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "success@example.com")
    instance = await make_filter(db_session, user)
    started_at = now - timedelta(seconds=100)

    await make_run(db_session, instance, started_at=started_at, requests=3, retries=1)
    await make_run(db_session, instance, started_at=started_at, requests=2, blocked=2)
    await make_run(db_session, instance, started_at=started_at, status=PollRunStatus.FAILED)
    await make_run(db_session, instance, started_at=started_at, status=PollRunStatus.LOCKED)
    await make_run(db_session, instance, started_at=started_at, status=PollRunStatus.BUSY)
    await make_run(
        db_session, instance, started_at=started_at, status=PollRunStatus.SKIPPED, backoff=True
    )

    stats = await poll_stats(db_session, since=now - WINDOW)

    assert (stats.total, stats.ok, stats.failed) == (6, 2, 1)
    assert (stats.locked, stats.busy, stats.skipped, stats.backoff) == (1, 1, 1, 1)
    assert share(stats.ok, stats.total) == 2 / 6
    assert (stats.requests, stats.blocked, stats.retries) == (5, 2, 1)
    assert share(stats.blocked, stats.requests) == 0.4
    assert (stats.passes_blocked, stats.passes_retried) == (1, 1)


async def test_empty_passes_ignore_seeding_and_passes_that_did_not_happen(
    db_session: AsyncSession,
) -> None:
    """Верхня межа економії рахується по тому, що справді ходило в OLX."""
    now = datetime.now(UTC)
    user = await make_user(db_session, "empty@example.com")
    instance = await make_filter(db_session, user)
    started_at = now - timedelta(seconds=100)

    await make_run(db_session, instance, started_at=started_at)  # порожній
    await make_run(db_session, instance, started_at=started_at, listings_changed=1)
    await make_run(
        db_session, instance, started_at=started_at, listings_created=2, matches=2, notifications=2
    )
    await make_run(db_session, instance, started_at=started_at, seeding=True, listings_created=9)
    await make_run(db_session, instance, started_at=started_at, status=PollRunStatus.BUSY)

    stats = await poll_stats(db_session, since=now - WINDOW)

    assert stats.counted == 3  # сівба і брак слота — не проходи в цій частці
    assert stats.without_listings == 1
    assert stats.without_matches == 2
    assert stats.without_notifications == 2
    assert share(stats.without_listings, stats.counted) == 1 / 3


async def test_poll_stats_on_an_empty_database_are_all_zeroes(db_session: AsyncSession) -> None:
    """Нулі, а не виняток, — і жодної частки, яку не було з чого порахувати."""
    stats = await poll_stats(db_session, since=datetime.now(UTC) - WINDOW)

    assert (stats.total, stats.ok, stats.counted, stats.requests) == (0, 0, 0, 0)
    assert share(stats.ok, stats.total) is None
    assert share(stats.without_listings, stats.counted) is None
