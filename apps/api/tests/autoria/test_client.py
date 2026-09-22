"""`AutoRiaClient` — контракт `OlxSearcher`, ввічливість і обробка помилок.

Мережі немає: `httpx.MockTransport` підставлений у той самий клієнт, який пішов
би в прод. Тобто перевіряється справжній код, а не його спрощена копія.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

import httpx
import pytest

from app.autoria import (
    FEED_PAGE_SIZE,
    FEED_PATH,
    AutoRiaBlockedError,
    AutoRiaClient,
    AutoRiaHTTPError,
    AutoRiaRateLimitError,
    AutoRiaServerError,
    AutoRiaTransportError,
)
from app.schemas.filter import FilterParams
from app.services.polling import OlxSearcher
from tests.autoria.conftest import html_response

#: Фільтр за самою категорією легкових авто — **без тексту й без цін**.
#:
#: ⚠️ Звужувати його тут не можна. Умови фільтра тепер справді застосовуються
#: (`app/autoria/matching.py`), тож `query="iveco"` лишив би від фікстури одну
#: картку з трьох, і тести цього файла — про HTTP, ретраї й пагінацію — мовчки
#: міряли б відсів. Сам відсів перевіряє `tests/autoria/test_matching.py`.
PARAMS = FilterParams(category_id=108)


# ─────────────────────────── контракт OlxSearcher ───────────────────────────


def test_client_satisfies_the_searcher_protocol() -> None:
    """🔴 Головне твердження задачі: клієнт структурно є `OlxSearcher`.

    `Protocol` без `runtime_checkable` не перевіряється `isinstance`, тож
    перевіряємо те, що насправді потрібно `FilterPoller`: обидва імені є, і
    `iter_search` — асинхронний генератор.
    """
    client = AutoRiaClient(transport=httpx.MockTransport(lambda _: html_response(200)))
    # `OlxSearcher` — не `runtime_checkable`, тож `isinstance` тут не працює
    # принципово. Замість нього — mypy (він перевіряє це статично, див.
    # `_accepts_searcher` нижче) і перелік того, що справді читає `FilterPoller`.
    _accepts_searcher(client)
    assert hasattr(client, "stats")
    assert inspect.isasyncgenfunction(AutoRiaClient.iter_search)
    # Сигнатура має приймати рівно те, чим її кличе `FilterPoller`.
    signature = inspect.signature(AutoRiaClient.iter_search)
    assert {"params", "should_continue", "limit", "offset", "max_pages"} <= set(
        signature.parameters
    )


def _accepts_searcher(searcher: OlxSearcher) -> OlxSearcher:
    """Функція існує заради mypy: сюди проходить лише справжній `OlxSearcher`.

    Саме тут ловиться розходження з протоколом — не в рантаймі, а на
    `make lint`. Якщо `AutoRiaClient` колись перестане відповідати контракту,
    впаде типізація, а не тест.
    """
    return searcher


async def test_stats_count_requests(make_client: Any, feed_html: str) -> None:
    """`stats` накопичує походи — з них прохід робить рядок у `poll_runs`."""
    client, _ = make_client(html_response(200, feed_html))
    assert client.stats.requests == 0
    await client.search(PARAMS)
    assert client.stats.requests == 1
    assert client.stats.blocked == 0
    assert client.stats.retries == 0


async def test_stats_since_gives_the_delta(make_client: Any, feed_html: str) -> None:
    """Зріз «до» і «після» дає рівно те, що витратив цей прохід."""
    client, _ = make_client(html_response(200, feed_html))
    before = client.stats
    await client.search(PARAMS)
    await client.search(PARAMS)
    assert client.stats.since(before).requests == 2


# ─────────────────────────────── пошук ───────────────────────────────


async def test_search_returns_offers_from_the_feed(make_client: Any, feed_html: str) -> None:
    """Сторінка стрічки → `SearchPage` з розібраними оголошеннями."""
    client, fake = make_client(html_response(200, feed_html))
    page = await client.search(PARAMS)

    assert len(page.offers) == 3
    assert page.has_next is True
    assert page.limit == FEED_PAGE_SIZE
    assert page.offset == 0
    assert fake.last_request.url.path == FEED_PATH


async def test_promoted_stays_empty(make_client: Any, feed_html: str) -> None:
    """Промо окремим списком не виділяється — усі картки в органіці.

    На відміну від OLX, промо-слоти AUTO.RIA несуть той самий час публікації й
    з боку відсічки свіжості нічим не відрізняються.
    """
    client, _ = make_client(html_response(200, feed_html))
    page = await client.search(PARAMS)
    assert page.promoted == ()
    assert page.promoted_indexes == ()


async def test_no_filter_parameters_are_sent(make_client: Any, feed_html: str) -> None:
    """🔴 У стрічку їде **лише** номер сторінки й розмір — більше нічого.

    Стрічка не приймає жодного фільтра через query: вимір #980 перевірив 12
    кандидатів на 32 запитах, усі віддали ту саму вибірку, що й базова стрічка.
    `q` серед них — і саме тому він звідси прибраний: параметр, який нічого не
    робить, бреше читачеві коду, а «раптом колись запрацює» означало б, що
    вибірка одного дня зміниться без жодної нашої правки.

    Умови фільтра застосовуються до вже розібраних карток
    (`app/autoria/matching.py`), і на це є `tests/autoria/test_matching.py`.
    """
    client, fake = make_client(html_response(200, feed_html))
    await client.search(FilterParams(query="iveco daily", price_to=9000, currency="USD"), page=2)
    assert dict(fake.last_request.url.params) == {"page": "2", "size": str(FEED_PAGE_SIZE)}


# ─────────────────────────────── пагінація ───────────────────────────────


async def test_iter_search_stops_on_predicate(make_client: Any, feed_html: str) -> None:
    """Предикат «не треба далі» зупиняє догортання після першої ж сторінки."""
    client, fake = make_client(html_response(200, feed_html))
    pages = [page async for page in client.iter_search(PARAMS, should_continue=lambda _: False)]
    assert len(pages) == 1
    assert fake.calls == 1


async def test_iter_search_respects_max_pages(make_client: Any, feed_html: str) -> None:
    """Стеля сторінок тримається навіть на предикаті, який завжди каже «далі»."""
    client, fake = make_client(html_response(200, feed_html))
    pages = [
        page
        async for page in client.iter_search(PARAMS, should_continue=lambda _: True, max_pages=3)
    ]
    assert len(pages) == 3
    assert fake.calls == 3


async def test_iter_search_stops_when_feed_has_no_next(make_client: Any, feed_empty: str) -> None:
    """Остання сторінка стрічки зупиняє догортання, хай би що казав предикат."""
    client, fake = make_client(html_response(200, feed_empty))
    pages = [page async for page in client.iter_search(PARAMS, should_continue=lambda _: True)]
    assert len(pages) == 1
    assert pages[0].offers == ()
    assert fake.calls == 1


async def test_async_predicate_is_awaited(make_client: Any, feed_html: str) -> None:
    """Предикат може бути асинхронним — наступна сторінка вирішується за станом у БД."""
    client, _ = make_client(html_response(200, feed_html))
    seen: list[int] = []

    async def should_continue(page: Any) -> bool:
        seen.append(page.offset)
        return len(seen) < 2

    pages = [page async for page in client.iter_search(PARAMS, should_continue=should_continue)]
    assert len(pages) == 2
    assert seen == [0, FEED_PAGE_SIZE]


async def test_offset_translates_to_a_page_number(make_client: Any, feed_html: str) -> None:
    """`offset` у контракті — в елементах; стрічка знає лише номер сторінки."""
    client, fake = make_client(html_response(200, feed_html))
    pages = [
        page
        async for page in client.iter_search(
            PARAMS, should_continue=lambda _: False, offset=FEED_PAGE_SIZE * 2
        )
    ]
    assert dict(fake.last_request.url.params)["page"] == "3"
    assert pages[0].offset == FEED_PAGE_SIZE * 2


# ─────────────────────────── помилки й ретраї ───────────────────────────


async def test_403_is_a_loud_separate_error(make_client: Any) -> None:
    """🔴 403 — не «щось пішло не так», а «нас ріже WAF».

    Клієнт обхід не робить — і це сторож межі, а не тимчасова поведінка: після
    запуску М12 (§2.6 `docs/roadmap.md`) обхід живе в окремому сервісі, а сюди
    він не заповзає. Тест має лишитись зеленим і тоді.
    """
    client, fake = make_client(html_response(403))
    with pytest.raises(AutoRiaBlockedError):
        await client.search(PARAMS)
    # Жодного повтору: ретраїти блокування безглуздо, а наполегливість тут ще й
    # непристойна — це чужий продакшн.
    assert fake.calls == 1
    assert client.stats.blocked == 1


async def test_429_is_retried(make_client: Any, no_sleep: list[float]) -> None:
    """429 — єдина 4xx, яку має сенс повторити."""
    client, fake = make_client([html_response(429), html_response(429), html_response(429)])
    with pytest.raises(AutoRiaRateLimitError):
        await client.search(PARAMS)
    assert fake.calls == 4  # перша спроба + три ретраї
    assert client.stats.retries == 3


async def test_500_is_retried_then_succeeds(
    make_client: Any, feed_html: str, no_sleep: list[float]
) -> None:
    """5xx — на боці джерела, повторюємо з бекофом і врешті отримуємо сторінку."""
    client, fake = make_client([html_response(503), html_response(200, feed_html)])
    page = await client.search(PARAMS)
    assert len(page.offers) == 3
    assert fake.calls == 2
    assert client.stats.retries == 1


async def test_backoff_grows_exponentially(make_client: Any, no_sleep: list[float]) -> None:
    """Бекоф росте, а не довбить у сталому темпі."""
    client, _ = make_client([html_response(503)])
    with pytest.raises(AutoRiaServerError):
        await client.search(PARAMS)
    assert len(no_sleep) == 3
    # Джитер робить числа неточними, тому порівнюємо порядок, а не значення.
    assert no_sleep[0] < no_sleep[1] < no_sleep[2]


async def test_other_4xx_is_not_retried(make_client: Any, no_sleep: list[float]) -> None:
    """Решта 4xx не повторюється: «ти неправильно склав запит» не змінить думки."""
    client, fake = make_client(html_response(404))
    with pytest.raises(AutoRiaHTTPError):
        await client.search(PARAMS)
    assert fake.calls == 1
    assert no_sleep == []


async def test_transport_failure_is_retried(no_sleep: list[float]) -> None:
    """Обрив мережі — те саме, що 5xx: повторюємо, потім здаємось із своїм типом."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("не достукались", request=request)

    client = AutoRiaClient(
        base_url="https://autoria.test",
        transport=httpx.MockTransport(handler),
        min_request_interval=0,
    )
    try:
        with pytest.raises(AutoRiaTransportError):
            await client.search(PARAMS)
        assert calls == 4
        assert client.stats.retries == 3
    finally:
        await client.aclose()


# ─────────────────────────── ввічливість ───────────────────────────


async def test_polite_pause_between_requests(feed_html: str) -> None:
    """🔴 Пауза ввічливості обов'язкова — це чужий продакшн.

    Перевіряємо саме затримку, а не наявність поля: клієнт, у якого пауза
    налаштована, але не витримується, гірший за клієнт без паузи — він створює
    хибне відчуття безпеки.
    """
    transport = httpx.MockTransport(lambda _: html_response(200, feed_html))
    client = AutoRiaClient(
        base_url="https://autoria.test", transport=transport, min_request_interval=0.2
    )
    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        await client.search(PARAMS)
        await client.search(PARAMS)
        assert loop.time() - started >= 0.2
    finally:
        await client.aclose()


async def test_user_agent_is_our_own(make_client: Any, feed_html: str) -> None:
    """⚠️ UA власний, не підміна під браузер (§12.1) — і саме з ним були 200.

    Лишається чинним і після запуску М12 (§2.6): браузерний відбиток — справа
    того сервісу, а не цього клієнта.
    """
    client, fake = make_client(html_response(200, feed_html))
    await client.search(PARAMS)
    user_agent = fake.last_request.headers["user-agent"]
    assert user_agent.startswith("olx-monitor/")
    assert "Mozilla" not in user_agent


async def test_client_closes_cleanly(make_client: Any, feed_html: str) -> None:
    """Контекстний менеджер закриває з'єднання — як у `OlxClient`."""
    client, _ = make_client(html_response(200, feed_html))
    async with client as opened:
        assert opened is client
