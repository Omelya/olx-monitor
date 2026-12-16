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

4. **Прапорець живе в БД, а оточення — лише дефолт.** Вимикач мусить діяти
   без редеплою, інакше «одним прапорцем» насправді означає «одним деплоєм».
   Тут перевіряється саме пріоритет: рядок у `runtime_settings` перекриває
   `AUTORIA_ENABLED` в обидва боки, а порожня таблиця лишає поведінку рівно
   такою, якою вона була до появи цієї таблиці.

5. **Увімкнений прапорець — це ще не «всім фільтрам».** Стрічка AUTO.RIA одна
   й зашита намертво (вживані легкові авто), тож фільтр про нерухомість
   приносив би з неї картки авто за словом «квартира» — рівно та скарга, з
   якої виросла задача #978. Ворота стоять поруч із прапорцем і мають рівно
   ту саму властивість: «не наш фільтр» означає **жодного** `AutoRiaClient`.

Точка, яку всі тести смикають, — `_run_poll` (`app/tasks/polling.py`):
єдине місце в проєкті, де вибирається джерело. Навмисно не `_poll` — той тягне
за собою лок, слот і бекоф на Redis, а предмет цього файлу до координації
стосунку не має.

⚠️ **У мережу не ходить жоден із тестів.** OLX підставний (`FakeOlx` із
`tests/test_polling.py`), AUTO.RIA — справжній `AutoRiaClient` на збереженому
HTML із фікстур задачі #816 і підставним транспортом.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any, Final

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    RUNTIME_AUTORIA_ENABLED,
    Filter,
    Listing,
    ListingSource,
    Notification,
    PollRun,
    RuntimeSetting,
)
from app.olx import taxonomy
from app.services import runtime_settings
from app.services.polling import PollStatus
from app.tasks.polling import _autoria_enabled, _run_poll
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
    return load_feed("search-audi-a3")


@pytest.fixture(autouse=True)
def _clean_flag_cache() -> Iterator[None]:
    """Забути закешований прапорець до й після кожного тесту.

    🔴 **Без цього тести цього файлу труїли б один одного.**
    `app/services/runtime_settings.py` тримає значення 30 секунд у пам'яті
    процесу — строк, який весь набір проходить не один раз. Тест, що ввімкнув
    джерело рядком у базі, лишав би по собі закешоване `"true"`, і наступний,
    який чекає на дефолт, отримав би чуже значення; впало б при цьому
    щось третє, і не завжди.

    `autouse`, а не виклик у кожному тесті: пам'ятати про кеш мусить файл, а не
    людина, яка допише сюди наступний тест.
    """
    runtime_settings.invalidate()
    yield
    runtime_settings.invalidate()


@pytest.fixture(autouse=True)
def _clean_taxonomy_cache() -> Iterator[None]:
    """Забути закешоване дерево категорій до й після кожного тесту.

    Той самий мотив, що й у `_clean_flag_cache`: `app/olx/taxonomy.py` тримає
    мапу `id → parent_id` у пам'яті процесу довіку (`lru_cache`), і тест, який
    підміняє снімок, лишив би по собі чужу мапу наступним.
    """
    taxonomy.invalidate()
    yield
    taxonomy.invalidate()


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

    catalog = load_feed("catalog-audi-a3")

    def handler(request: httpx.Request) -> httpx.Response:
        # Фільтр із маркою спершу питає каталог (`app/autoria/catalog.py`).
        if request.url.path.startswith("/uk/legkovie/"):
            return httpx.Response(200, text=catalog)
        return httpx.Response(200, text=html)

    def factory(*_: Any, **__: Any) -> AutoRiaClient:
        return AutoRiaClient(
            base_url="https://autoria.test",
            transport=httpx.MockTransport(handler),
            min_request_interval=0,
        )

    return factory


@pytest.fixture(autouse=True)
def _forget_autoria_catalog() -> Iterator[None]:
    """Кеш каталогу AUTO.RIA живе на процес — між тестами його треба скидати."""
    from app.autoria.catalog import clear_cache

    clear_cache()
    yield
    clear_cache()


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


#: Категорія фільтра за замовчуванням у цьому файлі — «Легкові автомобілі».
#:
#: 🔴 **Не `85` («Мобільні телефони»), як у решті тестів, і це не дрібниця.**
#: Друге джерело ходить у стрічку вживаних легкових авто й відкрите лише
#: авто-фільтрам (`_autoria_suits_filter`, задача #978). Тести, які доводять
#: «джерело працює», мусять брати фільтр, якому це джерело взагалі належить, —
#: інакше вони зеленіли б і на реалізації, що не ходить в AUTO.RIA ніколи.
#:
#: ⚠️ **І без тексту — теж не дрібниця (задача #981).** Тут був
#: `"query": "passat b7"`, і поки стрічка мовчки ігнорувала `q`, це нічого не
#: значило. Тепер умови фільтра застосовуються на нашому боці
#: (`app/autoria/matching.py`), а Passat у фікстурі немає — тож текстовий запит
#: вирізав би всі три картки, і ці тести («друге джерело взагалі відпрацювало»)
#: почали б доводити протилежне тому, заради чого написані. Відбір перевіряє
#: `tests/autoria/test_matching.py`; тут перевіряється підключення.
CAR_PARAMS: Final = {"category_id": 108}


async def _olx_filter(
    session: AsyncSession, email: str, *, params: dict[str, Any] | None = None
) -> tuple[Filter, FakeOlx]:
    """Авто-фільтр і підставний OLX з одним свіжим оголошенням у видачі."""
    user = await make_user(session, email)
    instance = await make_filter(session, user, params=params or dict(CAR_PARAMS))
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
    assert sources.count(ListingSource.AUTO_RIA) == 6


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


async def test_summary_line_tells_an_empty_feed_from_a_filtered_out_one(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    used_cars_feed: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """🔴 «Карток у стрічці» — єдиний спосіб відрізнити злам від «не збіглось».

    Людина, яка ввімкнула джерело й нічого не отримала, до задачі #1057 не
    мала жодного способу зрозуміти, що сталось: усі числа підсумкового рядка
    рахуються **після** відсіву на нашому боці, тож і 403, і «у верхівці
    стрічки не було жодної Skoda» читалися однаково як нулі. У телеметрії
    другого джерела немає взагалі (див. тест вище), тож цей рядок у логах —
    єдине місце, де така різниця взагалі може бути видимою.

    Тут фільтр просить марку, якої у фікстурі немає (її там немає навмисно —
    див. докстрінг `tests/autoria/test_matching.py`). Правильна відповідь —
    «оголошень=0», але **при непорожній стрічці**.
    """
    instance, olx = await _olx_filter(db_session, "seen@example.com")
    instance.params = {**instance.params, "query": "skoda"}
    await db_session.commit()

    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_serving(used_cars_feed))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    with caplog.at_level(logging.INFO, logger="app.tasks.polling"):
        await _run_poll(instance.id)

    summary = next(m for m in caplog.messages if "друге джерело (AUTO.RIA): статус=" in m)
    assert "карток у стрічці=6" in summary
    assert "оголошень=0" in summary

    # Жодна картка не доїхала — саме через відсів, а не через порожню стрічку.
    assert not list(
        await db_session.scalars(
            select(Listing.source).where(Listing.source == ListingSource.AUTO_RIA)
        )
    )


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
    instance = await make_filter(db_session, user, params=dict(CAR_PARAMS))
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


# ─────────── 4. прапорець у БД перекриває оточення, а не навпаки ───────────


async def _store_flag(session: AsyncSession, *, value: str) -> None:
    """Покласти в `runtime_settings` сире значення, як його бачить БД.

    Саме рядком, а не через `set_bool()`: половина тестів нижче перевіряє, що
    робиться з **чужим** вмістом колонки (порожнім, написаним великими
    літерами, зіпсованим), а `set_bool()` пише лише `"true"`/`"false"` і такі
    значення просто не вміє створити.
    """
    session.add(RuntimeSetting(key=RUNTIME_AUTORIA_ENABLED, value=value))
    await session.flush()
    runtime_settings.invalidate()


async def test_empty_table_keeps_the_env_value(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, task_env: Callable[[FakeOlx], None]
) -> None:
    """Порожня таблиця — поведінка рівно така, як до появи таблиці.

    🔴 Це головна властивість усієї затії, а не окремий випадок. Прапорець у БД
    мав сенс лише тоді, коли його поява нічого не міняє на середовищах, де ним
    не користувалися: інакше міграція сама по собі стала б зміною поведінки
    сервісу, причому мовчазною.
    """
    _, olx = await _olx_filter(db_session, "empty-table@example.com")
    task_env(olx)

    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)
    assert await _autoria_enabled() is False

    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)
    runtime_settings.invalidate()
    assert await _autoria_enabled() is True


@pytest.mark.parametrize(
    ("stored", "env_default", "expected"),
    [
        ("true", False, True),
        ("false", True, False),
        ("TRUE", False, True),
        ("  false  ", True, False),
        ("1", False, True),
        ("0", True, False),
    ],
)
async def test_database_row_overrides_the_env(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    stored: str,
    env_default: bool,
    expected: bool,
) -> None:
    """Рядок у таблиці вирішує — і в обидва боки, не лише «ввімкнути».

    Вимкнути те, що ввімкнене оточенням, — саме той випадок, заради якого
    перемикач і заводився: джерело починає збоїти о третій ночі, і зупинити
    його має бути можна без збирання образу.

    Регістр і пробіли теж тут: у цю колонку заглядають і правлять руками через
    `psql`, і `"TRUE"`, набране людиною, не має означати «не розпізнано».
    """
    _, olx = await _olx_filter(db_session, f"override-{stored.strip()}-{env_default}@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", env_default)
    await _store_flag(db_session, value=stored)

    assert await _autoria_enabled() is expected


@pytest.mark.parametrize("junk", ["maybe", "", "  ", "yes-please", "2"])
async def test_unparsable_value_falls_back_to_the_env(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    junk: str,
) -> None:
    """Зіпсоване значення — це «рядка немає», а не «вимкнено».

    Різниця практична, а не формальна. Звести нерозпізнане до `False` означало
    б, що одруківка в `psql` тихо вимикає джерело й виглядає при цьому як
    свідоме рішення адміністратора. Повернення до дефолта з оточення лишає
    поведінку тією, яку хтось справді налаштовував.
    """
    _, olx = await _olx_filter(db_session, f"junk-{junk.strip() or 'blank'}@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)
    await _store_flag(db_session, value=junk)

    assert await _autoria_enabled() is True


async def test_database_flag_actually_stops_the_second_source(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, task_env: Callable[[FakeOlx], None]
) -> None:
    """Наскрізний доказ: `false` у базі при `AUTORIA_ENABLED=true` — жодного клієнта.

    Тести вище перевіряють значення, цей — наслідок. `ExplodingAutoRia` падає в
    конструкторі, тож пройти повз нього можна лише тоді, коли прапорець із бази
    справді дочитали **до** створення клієнта. Саме цю послідовність і вимагає
    критерій М10 від вимкненого джерела.
    """
    instance, olx = await _olx_filter(db_session, "db-off@example.com")
    task_env(olx)
    built: list[int] = []

    def spy(*_: Any, **__: Any) -> Any:
        # 🔴 Лічильник, а не `ExplodingAutoRia`. Виняток із конструктора тут не
        # годиться: `_run_second_source` ловить `except Exception` найширшим —
        # саме для цього він і стоїть, — тож AssertionError із фейкового
        # клієнта був би мовчки проковтнутий, і тест лишився б зеленим на
        # реалізації, яка прапорець з бази взагалі не читає. Перевірений
        # мутацією: із читанням через `settings.autoria_enabled` цей тест падає.
        built.append(1)
        raise AssertionError("не має створюватись")

    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", spy)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)
    await _store_flag(db_session, value="false")

    result = await _run_poll(instance.id)

    assert built == [], "прапорець з бази прочитали після створення клієнта — або не прочитали"
    assert result.status is PollStatus.OK
    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources == [ListingSource.OLX]


async def test_database_flag_actually_starts_the_second_source(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    used_cars_feed: str,
) -> None:
    """Дзеркальний випадок: `true` у базі при `AUTORIA_ENABLED=false` — джерело працює.

    Без цього тесту попередній був би задоволений реалізацією, яка просто
    ніколи не вмикає друге джерело.
    """
    instance, olx = await _olx_filter(db_session, "db-on@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_serving(used_cars_feed))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)
    await _store_flag(db_session, value="true")

    await _run_poll(instance.id)

    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources.count(ListingSource.AUTO_RIA) == 6


async def test_unreadable_database_falls_back_to_the_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Прапорець недочитався — беремо оточення, а не валимо прохід.

    🔴 Це та сама заборона, що й для самого другого джерела, тільки на рівень
    вище. Виняток, випущений з `_autoria_enabled`, дійшов би до `_poll`, а той
    поставив би на бекоф **весь фільтр** — тобто недоступна таблиця прапорців
    зупинила б походи в OLX. Зламане читання налаштування не має права зупиняти
    збір даних.
    """

    def explode() -> Any:
        raise RuntimeError("база недоступна")

    monkeypatch.setattr("app.tasks.polling.session_factory", explode)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)
    assert await _autoria_enabled() is False

    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)
    assert await _autoria_enabled() is True


async def test_value_is_cached_for_a_short_while(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, task_env: Callable[[FakeOlx], None]
) -> None:
    """Кеш існує — і він короткий, а не на час життя процесу.

    Обидві половини важливі. Перша: повторне читання не ходить у базу, інакше
    кеш не кеш. Друга, і головна: після `invalidate()` значення перечитується —
    саме це й відрізняє «перемикач діє за пів хвилини» від «перемикач діє з
    наступного перезапуску воркера», тобто від того, від чого ми тікали.
    """
    _, olx = await _olx_filter(db_session, "cache@example.com")
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", False)
    await _store_flag(db_session, value="true")

    assert await _autoria_enabled() is True

    # Значення в базі поїхало, а кеш ще тримає старе — і це не баг.
    await db_session.execute(
        update(RuntimeSetting)
        .where(RuntimeSetting.key == RUNTIME_AUTORIA_ENABLED)
        .values(value="false")
    )
    await db_session.flush()
    assert await _autoria_enabled() is True

    runtime_settings.invalidate()
    assert await _autoria_enabled() is False


# ───────── 5. увімкнено, але фільтр не авто — джерело не чіпають ─────────
#
# Стрічка AUTO.RIA одна: `/uk/car/used/`, вживані легкові авто. З фільтра в неї
# їде лише текст запиту, тому «квартира в центрі» повернула б звідти авто,
# знайдені за словом «квартира». Ворота — `_autoria_suits_filter`
# (`app/tasks/polling.py`), і перевіряється в них не результат, а те саме, що в
# секції 1: клієнта **не створювали**.


@pytest.mark.parametrize(
    ("category_id", "what"),
    [
        (1, "Нерухомість — корінь гілки, з якої й прийшла скарга"),
        (1610, "Комерційна нерухомість"),
        (85, "Мобільні телефони — дефолт решти тестів проєкту"),
        # 🔴 Найтонша межа з усіх: сестри «Легкових» по «Авто» (1532). Слово
        # «авто» в назві є, а стрічка `/uk/car/used/` віддала б замість них
        # легковики — тобто теж чужий товар, просто менш помітно.
        (222, "Вантажні автомобілі — сестра 108 по «Авто»"),
        (225, "Автобуси"),
        (1532, "«Авто» — батько 108, а не 108: під ним і вантажівки теж"),
        (2357, "Автозапчастини — «авто» в назві є, авто немає"),
        # Категорії, якої в таксономії немає взагалі (OLX прибрав, фільтр
        # лишився). Підйом по `parent_id` упирається в порожнечу — і це «ні».
        (99_999_999, "категорії немає в дереві"),
        (None, "категорії не вказано взагалі"),
    ],
)
async def test_non_car_filter_never_builds_the_client(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    category_id: int | None,
    what: str,
) -> None:
    """Прапорець увімкнено, але фільтр не про легкові авто — жодного клієнта.

    🔴 **Лічильник, а не `ExplodingAutoRia`** — з тієї ж причини, що й у
    `test_database_flag_actually_stops_the_second_source`. `_run_second_source`
    ловить `except Exception` найширшим (і саме для цього він там стоїть), тож
    AssertionError із конструктора фейкового клієнта був би мовчки проковтнутий,
    а тест лишився б зеленим на реалізації **без воріт узагалі**. Перевірено
    мутацією: з прибраним `_autoria_suits_filter` цей тест падає.

    `category_id=None` у списку навмисно: вгадувати категорію з тексту запиту
    заборонено — «passat» у назві фільтра ще не означає, що людина шукає авто,
    а ціна помилки тут — шквал чужих сповіщень.
    """
    params: dict[str, Any] = {"query": "квартира в центрі"}
    if category_id is not None:
        params["category_id"] = category_id
    instance, olx = await _olx_filter(db_session, f"nocar-{category_id}@example.com", params=params)
    task_env(olx)
    built: list[Any] = []

    def spy(*_: Any, **__: Any) -> Any:
        built.append(category_id)
        raise AssertionError("не має створюватись")

    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", spy)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    result = await _run_poll(instance.id)

    assert built == [], f"клієнт AUTO.RIA створили для фільтра, якому він не належить: {what}"
    assert result.status is PollStatus.OK, what
    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources == [ListingSource.OLX], what


@pytest.mark.parametrize(
    ("category_id", "what"),
    [
        (108, "самі «Легкові автомобілі»"),
        # Нащадок: під 108 лежать ~95 марок (`app/olx/data/categories.json`).
        # Ancestry рахується по `parent_id`, тож новий бренд у снімку
        # запрацює сам, без правок у коді.
        # Марка, а не корінь, — тож спершу запит до каталогу. Фікстура — Audi
        # A3, тому й марка Audi: з чужою марка відсіяла б усі картки.
        (969, "Audi — марка під 108"),
    ],
)
async def test_car_filter_runs_the_second_source(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
    used_cars_feed: str,
    category_id: int,
    what: str,
) -> None:
    """Дзеркало попереднього: авто-фільтр — і друге джерело справді працює.

    Без цієї половини ворота були б задоволені реалізацією, яка не пускає в
    AUTO.RIA взагалі нікого.
    """
    # Без тексту — з тієї ж причини, що й у `CAR_PARAMS`: перевіряємо ворота
    # за категорією, а не відбір за змістом картки.
    instance, olx = await _olx_filter(
        db_session,
        f"car-{category_id}@example.com",
        params={"category_id": category_id},
    )
    task_env(olx)
    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", _autoria_serving(used_cars_feed))
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    await _run_poll(instance.id)

    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources.count(ListingSource.AUTO_RIA) == 6, what


async def test_unreadable_taxonomy_closes_the_gate(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
) -> None:
    """Снімок категорій недоступний — у друге джерело не йдемо.

    🔴 Напрямок безпечного дефолту тут **протилежний** до `_autoria_enabled`, і
    це навмисно. Нечитабельний прапорець лишає поведінку попередньою, бо ціна
    помилки симетрична; нечитабельна таксономія — ні: «так» навмання означає
    сповіщення про авто тому, хто шукає квартиру. Зіпсований снімок при цьому
    не має валити прохід — статус лишається `OK`, інакше `_poll` пригальмував
    би фільтр бекофом через чужий файл.

    ⚠️ **Фільтр тут — марка (973 BMW), а не сама 108.** Рівність кореню —
    константа в коді, і дерево для неї не потрібне взагалі: фільтр рівно на
    «Легкових автомобілях» переживе втрату снімка й піде в AUTO.RIA, як і
    раніше. Зачиняються ворота саме там, де без дерева відповіді немає, —
    на нащадках.
    """
    instance, olx = await _olx_filter(
        db_session,
        "no-taxonomy@example.com",
        params={"query": "passat b7", "category_id": 973},
    )
    task_env(olx)
    monkeypatch.setattr("app.olx.taxonomy.load_categories", lambda: None)
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)
    built: list[int] = []

    def spy(*_: Any, **__: Any) -> Any:
        # Знову лічильник, а не виняток: див. тест вище.
        built.append(1)
        raise AssertionError("не має створюватись")

    monkeypatch.setattr("app.tasks.polling.AutoRiaClient", spy)

    result = await _run_poll(instance.id)

    assert built == [], "без таксономії ворота мають бути зачинені, а не відчинені"
    assert result.status is PollStatus.OK
    sources = list(await db_session.scalars(select(Listing.source)))
    assert sources == [ListingSource.OLX]


async def test_broken_second_source_on_a_car_filter_spares_the_first(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    task_env: Callable[[FakeOlx], None],
) -> None:
    """Ворота відчинені, за ними AUTO.RIA лежить — гарантія М10 не постраждала.

    Секція 3 доводить це саме по собі; тут те саме, але вже **крізь ворота**,
    щоб нова перевірка не могла тихо перетворити падіння другого джерела на
    падіння проходу: шлях «категорія підійшла → клієнт створився → впав» тепер
    довший, ніж був.
    """
    instance, olx = await _olx_filter(db_session, "car-broken@example.com")
    task_env(olx)
    monkeypatch.setattr(
        "app.tasks.polling.AutoRiaClient", _autoria_failing(RuntimeError("розмітку переписали"))
    )
    monkeypatch.setattr("app.tasks.polling.settings.autoria_enabled", True)

    result = await _run_poll(instance.id)

    assert result.status is PollStatus.OK
    assert result.listings_created == 1
    assert not await db_session.scalar(
        select(Listing.id).where(Listing.source == ListingSource.AUTO_RIA).limit(1)
    )
