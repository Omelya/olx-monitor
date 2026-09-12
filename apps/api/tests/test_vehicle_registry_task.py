"""Задача імпорту реєстру МВС координує рівно те, що має, і нічого більше.

Тут перевіряється **не імпорт** — його стереже `test_vehicle_registry_import.py`
на справжніх CSV, — а три властивості обгортки, кожна з яких мовчки зламається,
якщо її не тримати тестом:

1. **лок працює** — другий одночасний виклик виходить, не зробивши роботи. Тут
   це важить більше, ніж у сусідніх задач: подвійний прохід коштує не зайвий
   `SELECT`, а 50-115 МБ трафіку й мільйони `INSERT`;
2. **задача бере один рік за тік і найраніший незалитий** — саме це робить
   перше наповнення (шість років, години роботи) продовжуваним і не дає йому
   вмирати об межу часу;
3. **закриті роки не качаються повторно** — на рівні вибору року, а не лише
   всередині сервісу.

🔴 **Мережі тут немає взагалі, і сервіс імпорту підмінений.** Справжній
`import_registry_year` пішов би в `data.gov.ua`, а задача про вміст файла нічого
не знає — їй достатньо знати, який рік вона попросила залити. База справжня:
вибір року читається саме з `vehicle_registry_imports`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime

import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import RedisLock
from app.models import VehicleRegistryImport
from app.mvs import MIN_YEAR
from app.services.vehicle_registry_import import RegistryImportReport, select_pending_year
from app.tasks import vehicle_registry as registry_task
from app.tasks.vehicle_registry import REGISTRY_IMPORT_LOCK_KEY, _run


@pytest.fixture
async def registry_redis(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeRedis]:
    """Свій Redis на тест: лок імпорту не має протікати між тестами."""
    client = FakeRedis(decode_responses=True)
    monkeypatch.setattr(registry_task, "redis_client", client)
    yield client
    await client.aclose()


@pytest.fixture
def use_test_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    """Задача працює в сесії тесту — інакше вона не побачила б його рядків.

    Сесія віддається **без закриття**: вона належить фікстурі `db_session`, яка
    відкотить транзакцію після тесту.
    """

    @asynccontextmanager
    async def _open() -> AsyncIterator[AsyncSession]:
        yield db_session

    monkeypatch.setattr(registry_task, "session_factory", _open)


@pytest.fixture
def imported_years(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """Підміна сервісу імпорту: записує рік і не ходить нікуди.

    Роки, які задача попросила залити, — це і є те, що тут перевіряється.
    """
    asked: list[int] = []

    async def _fake_import(session: AsyncSession, year: int) -> RegistryImportReport:
        asked.append(year)
        return RegistryImportReport(year=year, rows_read=10, rows_written=10)

    monkeypatch.setattr(registry_task, "import_registry_year", _fake_import)
    yield asked


async def _remember(session: AsyncSession, year: int, *, closed: bool = True) -> None:
    """Позначити рік як уже залитий — так, як це робить сам сервіс."""
    session.add(
        VehicleRegistryImport(
            source_year=year,
            resource_id=f"resource-{year}",
            resource_modified_at=datetime(year + 1, 1, 5, tzinfo=UTC),
            imported_at=datetime.now(UTC),
            is_closed=closed,
        )
    )
    await session.flush()


# ─────────────────────────── лок на прохід ───────────────────────────


async def test_second_run_exits_without_importing_anything(
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """🔴 Лок уже взято — задача виходить, не завантаживши ні байта.

    Найдорожчий лок у проєкті: без нього два воркери качають той самий рік
    одночасно, а це десятки мегабайтів і мільйони `INSERT` дарма.
    """
    held = RedisLock(registry_redis, REGISTRY_IMPORT_LOCK_KEY, ttl_seconds=60)
    assert await held.acquire() is True

    report = await _run()

    assert imported_years == [], "під чужим локом задача все одно пішла качати"
    assert report.rows_read == 0
    assert report.skipped_closed is True


async def test_lock_is_released_after_a_normal_run(
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """Після проходу лок знято — наступний тік не чекає шість годин на TTL."""
    await _run()

    assert imported_years != []
    assert await registry_redis.get(REGISTRY_IMPORT_LOCK_KEY) is None


async def test_lock_is_released_when_the_import_blows_up(
    registry_redis: FakeRedis,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Імпорт упав — лок усе одно знято, інакше імпорт стоїть до кінця TTL.

    З шестигодинним TTL ціна незнятого локу — доба простою, а не хвилини.
    """

    async def _boom(session: AsyncSession, year: int) -> RegistryImportReport:
        raise RuntimeError("data.gov.ua віддав 500")

    monkeypatch.setattr(registry_task, "import_registry_year", _boom)

    with pytest.raises(RuntimeError):
        await _run()

    assert await registry_redis.get(REGISTRY_IMPORT_LOCK_KEY) is None


# ──────────────────────── вибір року на тік ────────────────────────


async def test_one_tick_imports_exactly_one_year(
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """🔴 Один рік за тік, а не всі шість: інакше задача вмирає об межу часу."""
    await _run()

    assert len(imported_years) == 1


async def test_the_earliest_unseen_year_goes_first(
    db_session: AsyncSession,
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """Наповнення йде від найдавнішого: порядок роботи має бути передбачуваним."""
    await _run()

    assert imported_years == [MIN_YEAR]


async def test_next_tick_takes_the_next_unseen_year(
    db_session: AsyncSession,
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """Наступний тік просувається далі, а не бере той самий рік знову.

    Це і є «продовжуваність»: шість тіків — шість років, без жодної координації
    між ними, крім рядків у `vehicle_registry_imports`.
    """
    await _remember(db_session, MIN_YEAR)

    await _run()

    assert imported_years == [MIN_YEAR + 1]


async def test_closed_years_are_not_downloaded_twice(
    db_session: AsyncSession,
    registry_redis: FakeRedis,
    use_test_session: None,
    imported_years: list[int],
) -> None:
    """🔴 Усі закриті роки залиті — тік бере поточний, а не перекачує старі.

    Це та властивість, заради якої існує `vehicle_registry_imports`: без неї
    кожен тік качав би 580 МБ замість 50.
    """
    current_year = datetime.now(UTC).year
    for year in range(MIN_YEAR, current_year):
        await _remember(db_session, year)

    await _run()

    assert imported_years == [current_year], "тік узяв закритий рік замість поточного"


# ──────────────────── `select_pending_year` окремо ────────────────────


async def test_pending_year_falls_back_to_the_current_one(db_session: AsyncSession) -> None:
    """Усі роки бачені — перезаливається поточний, і тільки він."""
    for year in range(MIN_YEAR, 2027):
        await _remember(db_session, year)

    assert await select_pending_year(db_session, today=date(2026, 9, 12)) == 2026


async def test_pending_year_ignores_years_above_today(db_session: AsyncSession) -> None:
    """Рік із майбутнього в наборі не існує — і в вибірку не потрапляє."""
    assert await select_pending_year(db_session, today=date(2023, 6, 1)) == MIN_YEAR

    for year in range(MIN_YEAR, 2024):
        await _remember(db_session, year)

    assert await select_pending_year(db_session, today=date(2023, 6, 1)) == 2023


async def test_pending_year_is_none_before_the_registry_exists(db_session: AsyncSession) -> None:
    """До `MIN_YEAR` набір не має колонки VIN — качати нічого."""
    assert await select_pending_year(db_session, today=date(MIN_YEAR - 1, 12, 31)) is None
