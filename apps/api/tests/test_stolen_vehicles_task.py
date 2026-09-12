"""Задача імпорту реєстру розшуку координує рівно те, що має, і нічого більше.

Тут перевіряється **не імпорт** — його стереже `test_stolen_vehicles_import.py`
на справжніх JSON-знімках, — а чотири властивості обгортки:

1. **лок працює** — другий одночасний виклик виходить, не зробивши роботи (без
   нього два воркери качають один і той самий 35-мегабайтний файл);
2. **лок знімається** і після успіху, і після винятку;
3. **тихий дрейф джерела видно** — знімок, що схуд більш ніж на
   `CARSWANTED_SHRINK_WARN_RATIO`, дає `warning` з обома числами;
4. **попередження не скасовує заливання** — дані все одно комітяться.

🔴 **Мережі тут немає, сервіс імпорту підмінений.** Справжній
`import_stolen_vehicles` пішов би в `data.gov.ua` по 35 МБ. База справжня:
попереднє число рядків задача читає саме з `registry_imports`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.locks import RedisLock
from app.models import RegistryImport
from app.models.registry_import import REGISTRY_STOLEN_VEHICLES
from app.services.stolen_vehicles import StolenVehicleImportReport
from app.tasks import stolen_vehicles as stolen_task
from app.tasks.stolen_vehicles import STOLEN_VEHICLES_LOCK_KEY, _run


@pytest.fixture
async def stolen_redis(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeRedis]:
    """Свій Redis на тест: лок імпорту не має протікати між тестами."""
    client = FakeRedis(decode_responses=True)
    monkeypatch.setattr(stolen_task, "redis_client", client)
    yield client
    await client.aclose()


@pytest.fixture
def use_test_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    """Задача працює в сесії тесту — інакше вона не побачила б його рядків.

    Сесія віддається **без закриття**, а `commit()` задачі підмінений на
    `flush()`: справжній коміт закрив би транзакцію фікстури `db_session`, яку
    та відкочує після тесту.
    """

    @asynccontextmanager
    async def _open() -> AsyncIterator[AsyncSession]:
        yield db_session

    async def _flush_instead_of_commit() -> None:
        await db_session.flush()

    monkeypatch.setattr(stolen_task, "session_factory", _open)
    monkeypatch.setattr(db_session, "commit", _flush_instead_of_commit)


@pytest.fixture
def imports(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """Підміна сервісу: пише мітку в `registry_imports` і не ходить нікуди.

    Мітку писати обов'язково — саме з неї наступний прохід дізнається
    попереднє число рядків, і без неї перевірка дрейфу була б перевіркою
    підробки.
    """
    stored_by_call: list[int] = [54_000]
    calls: list[int] = []

    async def _fake_import(session: AsyncSession, **_kwargs: object) -> StolenVehicleImportReport:
        stored = stored_by_call[len(calls)] if len(calls) < len(stored_by_call) else 54_000
        calls.append(stored)
        await _remember(session, stored)
        return StolenVehicleImportReport(records=stored + 100, stored=stored, skipped=100)

    monkeypatch.setattr(stolen_task, "import_stolen_vehicles", _fake_import)
    yield calls


async def _remember(session: AsyncSession, rows: int) -> None:
    """Мітка «останній вдалий прохід», як її пише сам сервіс."""
    record = await session.get(RegistryImport, REGISTRY_STOLEN_VEHICLES)
    if record is None:
        session.add(
            RegistryImport(
                dataset=REGISTRY_STOLEN_VEHICLES,
                imported_at=datetime.now(UTC),
                rows=rows,
                skipped=0,
            )
        )
    else:
        record.rows = rows
        record.imported_at = datetime.now(UTC)
    await session.flush()


# ─────────────────────────── лок на прохід ───────────────────────────


async def test_second_run_exits_without_downloading_anything(
    stolen_redis: FakeRedis,
    use_test_session: None,
    imports: list[int],
) -> None:
    """🔴 Лок уже взято — задача виходить, не завантаживши ні байта."""
    held = RedisLock(stolen_redis, STOLEN_VEHICLES_LOCK_KEY, ttl_seconds=60)
    assert await held.acquire() is True

    report = await _run()

    assert imports == [], "під чужим локом задача все одно пішла качати"
    assert report.records == 0
    assert report.stored == 0


async def test_lock_is_released_after_a_normal_run(
    stolen_redis: FakeRedis,
    use_test_session: None,
    imports: list[int],
) -> None:
    """Після проходу лок знято — наступний тік не чекає на TTL."""
    await _run()

    assert imports != []
    assert await stolen_redis.get(STOLEN_VEHICLES_LOCK_KEY) is None


async def test_lock_is_released_when_the_import_blows_up(
    stolen_redis: FakeRedis,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Імпорт упав — лок усе одно знято, інакше імпорт стоїть до кінця TTL."""

    async def _boom(session: AsyncSession, **_kwargs: object) -> StolenVehicleImportReport:
        raise RuntimeError("data.gov.ua віддав 500")

    monkeypatch.setattr(stolen_task, "import_stolen_vehicles", _boom)

    with pytest.raises(RuntimeError):
        await _run()

    assert await stolen_redis.get(STOLEN_VEHICLES_LOCK_KEY) is None


# ───────────────────── тихий дрейф джерела ─────────────────────


async def test_a_shrunken_snapshot_is_reported_as_a_warning(
    db_session: AsyncSession,
    stolen_redis: FakeRedis,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """🔴 Джерело тихо загубило половину записів — це видно в логах.

    Поріг `carswanted_min_rows` тут не спрацював би: 27 тис. рядків більші за
    5 000 у п'ять разів, тобто прохід виглядав би цілком успішним.
    """
    await _remember(db_session, 54_000)

    async def _half(session: AsyncSession, **_kwargs: object) -> StolenVehicleImportReport:
        await _remember(session, 27_000)
        return StolenVehicleImportReport(records=40_000, stored=27_000, skipped=13_000)

    monkeypatch.setattr(stolen_task, "import_stolen_vehicles", _half)

    with caplog.at_level(logging.WARNING, logger=stolen_task.__name__):
        await _run()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "падіння знімка вдвічі пройшло мовчки"
    message = warnings[0].getMessage()
    assert "54000" in message and "27000" in message, message


async def test_a_shrunken_snapshot_is_still_imported(
    db_session: AsyncSession,
    stolen_redis: FakeRedis,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """⚠️ Попередження — сигнал людині, а не відмова заливати.

    Реєстр розшуку справді зменшується, коли авто знаходять; лишити
    користувача зі стухлим знімком через це було б гірше за рядок у логах.
    """
    await _remember(db_session, 54_000)

    async def _half(session: AsyncSession, **_kwargs: object) -> StolenVehicleImportReport:
        await _remember(session, 27_000)
        return StolenVehicleImportReport(records=40_000, stored=27_000, skipped=13_000)

    monkeypatch.setattr(stolen_task, "import_stolen_vehicles", _half)

    report = await _run()

    assert report.stored == 27_000
    rows = await db_session.scalar(
        select(RegistryImport.rows).where(RegistryImport.dataset == REGISTRY_STOLEN_VEHICLES)
    )
    assert rows == 27_000, "знімок не залито через попередження"


async def test_a_normal_snapshot_says_nothing(
    db_session: AsyncSession,
    stolen_redis: FakeRedis,
    use_test_session: None,
    imports: list[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Звичайне коливання реєстру не має будити нікого серед ночі."""
    await _remember(db_session, 55_000)

    with caplog.at_level(logging.WARNING, logger=stolen_task.__name__):
        await _run()

    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []


async def test_the_first_ever_run_has_nothing_to_compare_with(
    stolen_redis: FakeRedis,
    use_test_session: None,
    imports: list[int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Порівнювати першому проходу немає з чим — і мовчання тут правильне."""
    with caplog.at_level(logging.WARNING, logger=stolen_task.__name__):
        report = await _run()

    assert report.stored == 54_000
    assert [r for r in caplog.records if r.levelno == logging.WARNING] == []


# ─────────────────── реєстрація задачі й розкладу ───────────────────


def test_the_task_and_its_schedule_are_registered() -> None:
    """Так, як їх бачить воркер: спершу імпорт модулів, потім реєстр задач.

    Без `import_default_modules()` тут був би `NotRegistered` — модулі з
    `include` підвантажуються воркером, а не імпортом `app.worker` (урок #917).
    """
    from app.worker import celery_app

    celery_app.loader.import_default_modules()

    assert "app.tasks.stolen_vehicles.import_stolen_vehicles" in celery_app.tasks

    entry = celery_app.conf.beat_schedule["import-stolen-vehicles"]
    assert entry["task"] == "app.tasks.stolen_vehicles.import_stolen_vehicles"
    assert entry["schedule"] == float(24 * 60 * 60), "ритм реєстру розшуку — раз на добу"
    assert entry["options"]["expires"] == 24 * 60 * 60
