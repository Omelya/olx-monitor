"""Сторож часового поясу: доба агрегату не залежить від настройок з'єднання.

§7.9, п. 35. Борг, який закриває цей файл, був **не у виборі поясу, а у
відсутності сторожа**: `day` в `price_aggregates` рахувався виразом
`cast(published_at, Date)`, тобто в поясі сесії Postgres, а межі вікна — у
Python із `datetime.now(UTC)`. Два пояси, одне вікно. Працювало це випадково:
офіційний образ `postgres` дефолтиться в UTC, тож пояси збігалися.

Ціна розбіжності виміряна, а не припущена. На однакових даних і однаковому
30-денному вікні зміна **лише** `SET TIME ZONE` сесії давала (вимір задачі 780
на живих даних, і його відтворення на синтетичній добовій сітці — числа різні,
бо різні дані, але напрямок і порядок зсуву ті самі):

    пояс                  780 (живі)   відтворення
    UTC                        8920          8966
    Europe/Kyiv                9374          9019
    America/Los_Angeles        7892          8824
    Pacific/Kiritimati        11060          9120

Після закріплення всі чотири дають **одне й те саме** число.

⚠️ **Чому тести тут гнуть пояс, а не перевіряють настройку.** Перевірити, що в
`create_async_engine` передали `timezone=UTC`, означало б перевірити текст
власного коду. Ці тести роблять протилежне: ставлять сесії **ворожий** пояс і
вимагають, щоб відповідь не змінилася. Такий сторож переживе будь-який
рефакторинг способу закріплення — і впаде, якщо закріплення зникне.

`SET LOCAL` тримається до кінця транзакції, у якій живе тест (див.
`conftest.db_session`), і відкочується разом з нею — сусідні тести його не
бачать.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import Date, cast, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing, PriceAggregate
from app.services.price_aggregates import build_price_aggregates, day_expression
from tests.test_price_aggregates import seed

#: Крайні пояси, у яких доба зсувається в різні боки: UTC+14 і UTC−7. Саме на
#: них розкид у вимірі 780 був найбільшим.
HOSTILE_ZONES = ("Pacific/Kiritimati", "America/Los_Angeles", "Europe/Kyiv")

TODAY = date(2026, 9, 4)
NOW = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)

#: 22:00 UTC 4 вересня — це вже 5 вересня в Kiritimati (UTC+14) і все ще
#: 4 вересня в UTC. Мить обрана так, щоб доба «поїхала» від зміни поясу.
LATE_EVENING = datetime.combine(TODAY, time(22, 0), tzinfo=UTC)
#: 02:00 UTC 4 вересня — це ще 3 вересня в Лос-Анджелесі (UTC−7).
EARLY_MORNING = datetime.combine(TODAY, time(2, 0), tzinfo=UTC)


async def _set_zone(session: AsyncSession, zone: str) -> None:
    """Нав'язати сесії ворожий пояс до кінця транзакції тесту."""
    await session.execute(text(f"SET LOCAL TIME ZONE '{zone}'"))
    assert (await session.execute(text("SHOW TimeZone"))).scalar_one() == zone


@pytest.mark.parametrize("zone", HOSTILE_ZONES)
async def test_day_expression_ignores_the_session_timezone(
    db_session: AsyncSession, zone: str
) -> None:
    """Доба з `day_expression()` та сама в будь-якому поясі сесії.

    Найпряміший з усіх тестів тут: одна мить, чотири пояси, одна відповідь.
    Саме він упаде першим, якщо `AT TIME ZONE 'UTC'` зникне з виразу.
    """
    await seed(db_session, 1, published_at=LATE_EVENING)

    await _set_zone(db_session, "UTC")
    in_utc = (await db_session.execute(select(day_expression()))).scalar_one()

    await _set_zone(db_session, zone)
    in_hostile = (await db_session.execute(select(day_expression()))).scalar_one()

    assert in_utc == TODAY
    assert in_hostile == in_utc, (
        f"доба поїхала разом з поясом сесії: {in_utc} в UTC проти {in_hostile} в {zone}"
    )


async def test_bare_cast_really_does_move_with_the_timezone(db_session: AsyncSession) -> None:
    """🔴 Контрольний: без закріплення доба таки їде.

    Без цього тесту решта файлу нічого не варта — вона могла б бути зеленою
    просто тому, що зсув неможливий у принципі (скажімо, драйвер уже все звів
    до UTC сам). Тут прямо показано, що механізм зсуву **живий**: той самий
    рядок, той самий момент, різні пояси — і голий `cast` дає різні доби.

    ⚠️ Цей тест навмисно перевіряє поведінку, якої в коді вже НЕМАЄ: голий
    `cast(published_at, Date)` записаний тут же, локально. Якщо він колись
    почне збігатися з `day_expression()` у всіх поясах — значить, пояс
    закріпили ще й на рівні сервера, і тоді решта сторожів стала сліпою.
    """
    await seed(db_session, 1, published_at=LATE_EVENING)
    bare = cast(Listing.published_at, Date)

    await _set_zone(db_session, "UTC")
    in_utc = (await db_session.execute(select(bare))).scalar_one()

    await _set_zone(db_session, "Pacific/Kiritimati")
    in_kiritimati = (await db_session.execute(select(bare))).scalar_one()

    assert in_utc == TODAY
    assert in_kiritimati == TODAY + timedelta(days=1)


@pytest.mark.parametrize("zone", HOSTILE_ZONES)
async def test_aggregate_day_is_the_same_in_every_timezone(
    db_session: AsyncSession, zone: str
) -> None:
    """Прохід агрегації в ворожому поясі кладе рядок у ту саму добу.

    Це вже не про вираз, а про весь `build_price_aggregates`: сюди входять і
    межі вікна, і `group_by`, і надлишкова підказка планувальнику.
    """
    await seed(db_session, 1, published_at=LATE_EVENING)
    await seed(db_session, 2, published_at=EARLY_MORNING)

    await _set_zone(db_session, zone)
    # Одна доба, один ключ, один кошик — тому рядок агрегату теж один, на два
    # оголошення. Важливо саме це: обидва мають потрапити в ОДНУ добу.
    assert await build_price_aggregates(db_session, days=1, now=NOW) == 1

    rows = (await db_session.scalars(select(PriceAggregate))).all()
    assert [(row.day, row.listings) for row in rows] == [(TODAY, 2)], (
        f"у поясі {zone} рядки лягли не в ту добу: {[(r.day, r.listings) for r in rows]}"
    )


@pytest.mark.parametrize("zone", HOSTILE_ZONES)
async def test_window_holds_the_same_rows_in_every_timezone(
    db_session: AsyncSession, zone: str
) -> None:
    """🔴 Той самий вимір, що в задачі 780, — але як тест.

    Сітка оголошень по всіх годинах доби, вікно в 3 дні. У поясі, зсунутому на
    ±півдоби, край вікна захоплював би сусідню добу — і сумарна кількість
    зайшла б інша. Це рівно те, що дало розкид +24% на живих даних.
    """
    olx_id = 0
    for day_offset in range(-4, 2):
        for hour in (0, 2, 6, 12, 18, 22, 23):
            olx_id += 1
            await seed(
                db_session,
                olx_id,
                published_at=datetime.combine(TODAY, time(hour), tzinfo=UTC)
                + timedelta(days=day_offset),
            )

    window = (
        select(func.count())
        .select_from(Listing)
        .where(day_expression() >= TODAY - timedelta(days=2), day_expression() <= TODAY)
    )

    await _set_zone(db_session, "UTC")
    in_utc = (await db_session.execute(window)).scalar_one()

    await _set_zone(db_session, zone)
    in_hostile = (await db_session.execute(window)).scalar_one()

    assert in_utc == 21, "сітка засіяна не так, як задумано — 3 доби по 7 годин"
    assert in_hostile == in_utc, (
        f"вікно набрало інші рядки: {in_utc} в UTC проти {in_hostile} в {zone}"
    )


async def test_application_engine_pins_utc_regardless_of_server_default() -> None:
    """Движок застосунку нав'язує UTC, навіть якщо сервер каже інше.

    Другий рубіж із трьох (`app/core/db.py`). Перевіряється не текст константи,
    а поведінка: піднімаємо два з'єднання одним і тим самим DSN — з нашими
    `connect_args` і без них — попередньо змінивши дефолт на рівні бази. Без
    закріплення з'єднання підхоплює `Pacific/Kiritimati`.
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.db import CONNECT_ARGS
    from tests.conftest import TEST_DATABASE_URL

    admin = create_async_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    database = TEST_DATABASE_URL.rsplit("/", 1)[-1]
    try:
        async with admin.connect() as connection:
            await connection.execute(
                text(f"ALTER DATABASE \"{database}\" SET TimeZone TO 'Pacific/Kiritimati'")
            )
        try:
            pinned = create_async_engine(TEST_DATABASE_URL, connect_args=CONNECT_ARGS)
            bare = create_async_engine(TEST_DATABASE_URL)
            try:
                async with pinned.connect() as connection:
                    with_pin = (await connection.execute(text("SHOW TimeZone"))).scalar_one()
                async with bare.connect() as connection:
                    without_pin = (await connection.execute(text("SHOW TimeZone"))).scalar_one()
            finally:
                await pinned.dispose()
                await bare.dispose()

            assert with_pin == "UTC", "движок застосунку не закріплює пояс"
            assert without_pin == "Pacific/Kiritimati", (
                "дефолт бази не змінився — тест нічого не довів"
            )
        finally:
            async with admin.connect() as connection:
                await connection.execute(text(f'ALTER DATABASE "{database}" RESET TimeZone'))
    finally:
        await admin.dispose()


async def test_hostile_zone_survives_the_commit_inside_the_build(
    db_session: AsyncSession,
) -> None:
    """🔴 Сторож самого сторожа: `SET LOCAL` не злітає під час проходу.

    `build_price_aggregates` усередині робить `commit()`, а `SET LOCAL` живе
    рівно до кінця транзакції. Якби той `commit` закривав транзакцію по-справжньому,
    ворожий пояс злітав би ДО головного запиту — і тести вище були б зелені
    завжди, хоч би що робив код. Насправді сесія прив'язана до з'єднання в
    режимі `create_savepoint` (див. `conftest.db_session`), тож `commit()`
    фіксує лише SAVEPOINT, а пояс лишається. Ось перевірка саме цього.
    """
    await _set_zone(db_session, "Pacific/Kiritimati")
    await seed(db_session, 1, published_at=LATE_EVENING)
    await build_price_aggregates(db_session, days=1, now=NOW)

    still_hostile = (await db_session.execute(text("SHOW TimeZone"))).scalar_one()
    assert still_hostile == "Pacific/Kiritimati", (
        "ворожий пояс злетів під час проходу — сторожі вище нічого не стережуть"
    )
