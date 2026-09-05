"""Прапорець другого джерела: вимкнути можна, і перше від цього не постраждає.

Це дослівний критерій М10 (роадмап §2.5, блок М10; §2.5.2, крок 8): **«друге
джерело можна вимкнути одним прапорцем, не зачепивши перше»**. Перевіряється
саме друга половина фрази — та, яку найлегше пропустити. «Прапорець читається»
не доводить нічого; доводять три твердження нижче.

1. **Вимкнено (дефолт)** — прохід іде рівно в OLX. `AutoRiaClient` навіть не
   створюється, і це не читається з логів, а доводиться підставним класом,
   який падає на будь-якій спробі його збудувати.
2. **Увімкнено** — друге джерело справді працює й пише рядки з
   `source = auto_ria`, не чіпаючи рядків OLX.
3. **Друге джерело впало — перше вціліло.** Найважливіше з трьох. Друге
   джерело існує як страховка від зупинки першого (§12.2); джерело, падіння
   якого забирає з собою OLX, — це не страховка, а друга точка відмови, тобто
   погіршення того, заради чого М10 узагалі є.

Точка, яку всі три тести смикають, — `_run_poll` (`app/tasks/polling.py`):
єдине місце в проєкті, де вибирається джерело. Навмисно не `_poll` — той тягне
за собою лок, слот і бекоф на Redis, а предмет цього файлу до координації
стосунку не має.

⚠️ **У мережу не ходить жоден із тестів.** OLX підставний (`FakeOlx` із
`tests/test_polling.py`), AUTO.RIA — справжній `AutoRiaClient` на збереженому
HTML із фікстур задачі #816 і підставним транспортом.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Filter, Listing, ListingSource, Notification, PollRun
from app.services.polling import PollStatus
from app.tasks.polling import _run_poll
from tests.autoria.conftest import load_feed
from tests.test_polling import (
    FakeOlx,
    count,
    make_filter,
    make_user,
    offer_payload,
    search_payload,
)


@pytest.fixture(scope="session")
def used_cars_feed() -> str:
    """Нормальна стрічка AUTO.RIA — та сама фікстура, що в `tests/autoria/`.

    Береться через `load_feed`, а не через тамтешню фікстуру `feed_html`:
    `conftest.py` підпакета видно тільки всередині нього, а цей файл лежить
    рівнем вище.
    """
    return load_feed("feed-used-cars")


class ExplodingAutoRia:
    """Клієнт AUTO.RIA, якого не можна навіть створити.

    Саме конструктор, а не `iter_search`: доказ «джерело не чіпали» має падати
    на найпершій дії, інакше тест 1 прикрив би собою клієнта, який створюється,
    відкриває пул з'єднань і мовчки нічого не робить.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError(
            "AUTO.RIA не має створюватись, поки AUTORIA_ENABLED вимкнений — "
            "прохід мусить іти рівно в OLX"
        )


def _olx_returning(fake: FakeOlx) -> Callable[[], Any]:
    """`OlxClient` у задачі, підмінений на готовий підставний екземпляр."""

    class _Factory:
        def __call__(self) -> Any:
            return self

        async def __aenter__(self) -> FakeOlx:
            return fake

        async def __aexit__(self, *_: Any) -> None:
            return None

    return _Factory()


@asynccontextmanager
async def _shared_session(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Сесія тесту у вигляді контекстного менеджера — і без закриття.

    Той самий прийом, що в `tests/test_polling.py`: `_run_poll` відкрив би
    власну сесію повз транзакцію тесту, і її записів не було б ні видно, ні
    відкотити. Тут він потрібен двічі — обидва проходи беруть сесію окремо.
    """
    yield session


@pytest.fixture
def task_env(
    monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession
) -> Callable[[FakeOlx], None]:
    """Задача з підставленою сесією тесту й підставним OLX."""

    def setup(olx: FakeOlx) -> None:
        monkeypatch.setattr(
            "app.tasks.polling.session_factory", lambda: _shared_session(db_session)
        )
        monkeypatch.setattr("app.tasks.polling.OlxClient", _olx_returning(olx))

    return setup


def _autoria_serving(html: str) -> Callable[[], Any]:
    """Справжній `AutoRiaClient` на збереженому HTML — підставний лише транспорт.

    Клієнт саме справжній: підміняти його фейком означало б перевіряти власну
    вигадку замість коду, який пішов би в прод.
    """
    from app.autoria import AutoRiaClient

    def factory(*_: Any, **__: Any) -> AutoRiaClient:
        return AutoRiaClient(
            base_url="https://autoria.test",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text=html)),
            min_request_interval=0,
        )

    return factory


def _autoria_failing(exc: Exception) -> Callable[[], Any]:
    """Друге джерело, яке падає рівно так, як падало б наживо."""
    from app.autoria import AutoRiaClient

    def handler(_: httpx.Request) -> httpx.Response:
        raise exc

    def factory(*_: Any, **__: Any) -> AutoRiaClient:
        return AutoRiaClient(
            base_url="https://autoria.test",
            transport=httpx.MockTransport(handler),
            min_request_interval=0,
            max_retries=0,
        )

    return factory


async def _olx_filter(session: AsyncSession, email: str) -> tuple[Filter, FakeOlx]:
    """Фільтр і підставний OLX з одним свіжим оголошенням у видачі."""
    user = await make_user(session, email)
    instance = await make_filter(session, user)
    olx = FakeOlx(search_payload([offer_payload(1001, title="iPhone 15 з OLX")]))
    return instance, olx


# ───────────────────── 1. вимкнено: OLX і більше нічого ─────────────────────


async def test_disabled_flag_keeps_the_poll_olx_only(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, task_env: Callable[[FakeOlx], None]
) -> None:
    """Дефолт — прохід іде тільки в OLX, до AUTO.RIA не торкаються взагалі.

    Доказ — не відсутність рядків `auto_ria`, а `ExplodingAutoRia`: якби вибір
    джерела колись поїхав і клієнт почав створюватись «про всяк випадок», тест
    упав би на самому створенні, ще до першого запиту.
    """
    instance, olx = await _olx_filter(db_session, "off@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", ExplodingAutoRia)
    # Дефолт — саме той, який має бути в проді. Ставимо явно, щоб тест не
    # залежав від `.env` того, хто його запускає.
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)

    result = await _run_poll(instance.id)

    assert result.status is PollStatus.OK
    assert olx.calls == 1
    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources == [ListingSource.OLX]


async def test_disabled_flag_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Прапорець вимкнений із коробки — і це вимога, а не налаштування.

    До першого робочого проходу мають бути зняті два блокери від людини
    (зворотне посилання на AUTO.RIA і правова оцінка оферти, §2.5.2). Дефолт
    `True` означав би, що джерело поїде на прод із найближчим деплоєм —
    тобто раніше за обидва. Тест стоїть саме проти цієї правки.
    """
    from app.core.config import Settings

    monkeypatch.delenv("AUTORIA_ENABLED", raising=False)
    assert Settings(_env_file=None).autoria_enabled is False


# ───────────────────── 2. увімкнено: друге джерело пише ─────────────────────


async def test_enabled_flag_adds_the_second_source(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    used_cars_feed: str,
) -> None:
    """Прапорець увімкнено — у базі з'являються рядки обох джерел.

    Перше при цьому лишається на місці: рядок OLX не зникає, не переписується
    і не міняє джерела.
    """
    instance, olx = await _olx_filter(db_session, "on@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_serving(used_cars_feed))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    result = await _run_poll(instance.id)

    # Підсумок задачі — це підсумок OLX, і тільки його.
    assert result.status is PollStatus.OK
    assert result.offers == 1

    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources.count(ListingSource.OLX) == 1
    assert sources.count(ListingSource.AUTO_RIA) == 3


async def test_second_source_leaves_no_row_in_poll_runs(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    used_cars_feed: str,
) -> None:
    """Увімкнене друге джерело не подвоює телеметрію першого.

    🔴 Це не оптимізація, а та сама незалежність, тільки з боку вимірів.
    `poll_runs` **не має колонки джерела**, а `poll_stats` рахує частку
    успішних по всій таблиці (`app/services/telemetry.py`); з неї живе сторож
    `poll_health`, який на падінні частки пише адміну й світить `degraded`
    в `GET /health`. Рядок від AUTO.RIA міняв би вимір OLX — тобто зачіпав би
    перше джерело телеметрією, обійшовши всі перевірки вище.

    Ціна названа в конструкторі `FilterPoller`: проходів другого джерела в
    телеметрії не видно, поки в `poll_runs` не з'явиться джерело.
    """
    instance, olx = await _olx_filter(db_session, "runs@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_serving(used_cars_feed))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    await _run_poll(instance.id)

    assert await count(db_session, PollRun) == 1


# ────────────────── 3. друге впало — перше цілісіньке ──────────────────


@pytest.mark.parametrize(
    ("exc", "label"),
    [
        (httpx.ConnectError("з'єднання померло"), "мережа"),
        (RuntimeError("розмітку переписали"), "несподіваний виняток"),
    ],
)
async def test_broken_second_source_does_not_break_the_first(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    exc: Exception,
    label: str,
) -> None:
    """Найважливіший тест файлу: AUTO.RIA лежить — OLX працює як завжди.

    Перевіряються всі три наслідки, а не лише те, що виняток не вилетів:
    оголошення OLX **збережене**, сповіщення про нього **створене**, а підсумок
    проходу лишився `OK` — бо саме зі статусу `FAILED` виростає бекоф, тобто
    падіння другого джерела інакше пригальмувало б походи в перше.

    Обидва різновиди падіння тут навмисно: мережевий збій ловиться ієрархією
    помилок клієнта, а `RuntimeError` — ні, і саме заради другого в
    `_run_second_source` стоїть найширший `except Exception`.
    """
    user = await make_user(db_session, f"broken-{label}@example.com")
    instance = await make_filter(db_session, user)
    # Другий прохід по фільтру: перший був би тихим засіянням і сповіщень не
    # створив би — а довести треба саме те, що сповіщення вціліло.
    olx = FakeOlx(search_payload([offer_payload(2001, title="перше оголошення")]))
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", ExplodingAutoRia)
    await _run_poll(instance.id)
    assert await count(db_session, Notification) == 0  # тихе засіяння

    olx.set_pages(search_payload([offer_payload(2002, title="новинка з OLX")]))
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_failing(exc))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    result = await _run_poll(instance.id)

    # Статус — `OK`, а не `FAILED`: інакше `_poll` поставив би фільтр на бекоф
    # через несправність **чужого** джерела.
    assert result.status is PollStatus.OK
    assert result.listings_created == 1
    assert result.notifications == 1

    stored = list(await db_session.scalars(select(Listing.olx_id).order_by(Listing.olx_id)))
    assert stored == [2001, 2002]
    assert await count(db_session, Notification) == 1
    # Рядків AUTO.RIA не з'явилось — джерело справді не дійшло до запису.
    assert not await db_session.scalar(
        select(Listing.id).where(Listing.source == ListingSource.AUTO_RIA).limit(1)
    )


async def test_broken_second_source_does_not_escape_the_task(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, task_env: Callable[[FakeOlx], None]
) -> None:
    """Виняток другого джерела не долітає до `_poll` — інакше буде бекоф.

    Окремо від тесту вище, бо тут перевіряється не стан бази, а сама межа:
    `_run_poll` зобов'язаний повернути результат, а не кинути. Виняток,
    випущений звідси, `_poll` розцінив би як «прохід зламався» і пригальмував
    би **весь фільтр**, включно з походами в OLX.
    """
    instance, olx = await _olx_filter(db_session, "escape@example.com")
    task_env(olx)
    monkeypatch.setattr(
        "app.tasks.polling.AutoRiaClient", _autoria_failing(RuntimeError("що завгодно"))
    )
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    result = await _run_poll(instance.id)

    assert result.status is PollStatus.OK
