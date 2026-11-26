"""Поведінка HTTP-клієнта: транспорт, помилки, ретраї, пагінація.

Мережі тут немає — у справжній `OlxClient` підставляється `httpx.MockTransport`
(див. `conftest.py`). Тобто перевіряється саме той код, який піде в прод.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.olx import (
    MAX_LIMIT,
    MAX_OFFSET,
    NoAlpnSSLContext,
    OfferGoneError,
    OfferLiveness,
    OfferNotFoundError,
    OlxBadRequestError,
    OlxBlockedError,
    OlxClient,
    OlxParseError,
    OlxRateLimitError,
    OlxRequestStats,
    OlxServerError,
    OlxTransportError,
    SearchPage,
    build_ssl_context,
)
from app.schemas.filter import Currency, FilterParams, ItemState, OwnerType, SortBy
from tests.olx.conftest import FakeOlx, json_response

ClientFactory = Callable[..., tuple[OlxClient, FakeOlx]]

PARAMS = FilterParams(query="iphone 15", category_id=85, city_id=268)


# ──────────────────────────── HTTP/1.1 ────────────────────────────


def _spy_on_httpx(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Перехопити аргументи, з якими клієнт створює `httpx.AsyncClient`."""
    captured: dict[str, Any] = {}
    original = httpx.AsyncClient

    def spy(**kwargs: Any) -> httpx.AsyncClient:
        captured.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr("app.olx.client.httpx.AsyncClient", spy)
    return captured


def test_client_forces_http1(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP/2 → 403 від CloudFront (розвідка, §2.1) — і це не жарт про «колись».

    Тест ловить саме те, чого ми боїмося: чийсь рефакторинг або зміна дефолтів
    httpx приберуть `http2=False`, і сервіс ляже цілком, бо CloudFront ріже
    HTTP/2-фінгерпринт на **будь-якому** URL olx.ua, включно з головною.
    """
    captured = _spy_on_httpx(monkeypatch)
    OlxClient()

    assert captured["http2"] is False, "HTTP/2 має бути вимкнений явно — інакше 403"


def test_created_client_does_not_negotiate_http2() -> None:
    """Той самий інваріант, але вже на зібраному пулі з'єднань httpx.

    Перевірка навмисно м'яка: якщо httpx перейменує внутрішнє поле, тест не
    почне падати на порожньому місці — головний рубіж це `test_client_forces_http1`.
    """
    client = OlxClient()
    pool = getattr(client._client._transport, "_pool", None)

    assert getattr(pool, "_http2", False) is False


def test_client_uses_ssl_context_without_alpn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без цього контексту клієнт не працює взагалі — 403 на кожен запит.

    ⚠️ `http2=False` тут не рятує: httpcore однаково виставляє ALPN на з'єднанні,
    а WAF ріже саме за ним (жива перевірка 13.08.2026, таблиця — у
    `app/olx/tls.py`). Тому інваріант окремий і перевіряється окремо.
    """
    captured = _spy_on_httpx(monkeypatch)
    OlxClient()

    assert isinstance(captured["verify"], NoAlpnSSLContext)


def test_ssl_context_swallows_alpn_but_keeps_verification() -> None:
    """Обходимо фінгерпринт, а не безпеку: перевірка сертифікатів лишається."""
    context = build_ssl_context()

    context.set_alpn_protocols(["h2", "http/1.1"])

    assert context.ignored_alpn_protocols == ("h2", "http/1.1")
    assert context.check_hostname is True
    assert context.verify_mode is ssl.CERT_REQUIRED


def test_ssl_context_offers_only_forward_secret_ciphers() -> None:
    """Набір шифрів — browser-подібний, але без статичних RSA-наборів.

    Порядок шифрів ми міняємо заради фінгерпринта (в контейнері з OpenSSL 3.0
    без цього 403), і саме тому варто перевіряти, що разом із «схожістю на
    Chrome» у список не приїхали набори без forward secrecy.
    """
    names = [cipher["name"] for cipher in build_ssl_context().get_ciphers()]

    assert names, "порожній список шифрів — TLS просто не встановиться"
    # `TLS_*` — це набори TLS 1.3 (вони завжди увімкнені й теж forward secret).
    assert all(name.startswith(("TLS_", "ECDHE-")) for name in names), names


# ──────────────────────────── пошук ────────────────────────────


async def test_search_sends_mapped_params(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """У живий OLX має піти рівно те, що зібрав мапінг, — і саме на `/api/v1/offers/`."""
    client, fake = make_client(json_response(200, search_response))
    params = FilterParams(
        category_id=85,
        city_id=268,
        price_from=2000,
        state=[ItemState.USED],
        owner_type=OwnerType.PRIVATE,
        sort_by=SortBy.CREATED_AT_DESC,
        currency=Currency.UAH,
    )

    await client.search(params, limit=50, offset=50)

    request = fake.last_request
    assert request.url.path == "/api/v1/offers/"
    assert dict(request.url.params) == {
        "category_id": "85",
        "city_id": "268",
        "filter_float_price:from": "2000",
        "filter_enum_state[0]": "used",
        "owner_type": "private",
        "sort_by": "created_at:desc",
        "currency": "UAH",
        "limit": "50",
        "offset": "50",
    }


async def test_search_separates_promoted_from_organic(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """`limit` стосується лише органіки: промо приходять понад нього (§3.4)."""
    client, _ = make_client(json_response(200, search_response))

    page = await client.search(PARAMS, limit=25)

    assert isinstance(page, SearchPage)
    assert page.promoted_indexes == (0, 1, 2)
    assert len(page.promoted) == 3
    assert page.offers == ()


async def test_search_sends_realistic_user_agent(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """⚠️ UA — не косметика: з `python-httpx/...` WAF віддає 403 (див. `app/olx/tls.py`)."""
    client, fake = make_client(json_response(200, search_response))

    await client.search(PARAMS)

    user_agent = fake.last_request.headers["User-Agent"]
    assert "Mozilla/5.0" in user_agent
    assert "httpx" not in user_agent.lower()


@pytest.mark.parametrize(("limit", "offset"), [(0, 0), (51, 0), (50, -1), (50, MAX_OFFSET + 1)])
async def test_paging_bounds_are_checked_before_the_request(
    make_client: ClientFactory, limit: int, offset: int
) -> None:
    """`limit` ≤ 50 і `offset` ≤ 1000 — межі самого OLX (§3.3).

    Ловимо їх у себе, не витрачаючи запит до чужого сервера на очікуваний 400.
    """
    client, fake = make_client(json_response(200, {"data": []}))

    with pytest.raises(ValueError, match=r"limit|offset"):
        await client.search(PARAMS, limit=limit, offset=offset)

    assert fake.calls == 0


# ──────────────────────── одне оголошення ────────────────────────


async def test_active_offer_is_returned(
    make_client: ClientFactory, single_offer: dict[str, Any]
) -> None:
    client, fake = make_client(json_response(200, {"data": single_offer}))

    offer = await client.get_offer(930202706)

    assert offer.id == 930202706
    # v2, не v1: картку на v1 WAF ріже 403-ю (див. `_OFFER_DETAIL_PATH`).
    assert fake.last_request.url.path == "/api/v2/offers/930202706/"


async def test_gone_offer_has_a_list_body(make_client: ClientFactory) -> None:
    """⚠️ Тіло 410 — це `[]`, а не об'єкт з помилкою (§7).

    Наївний `response.json()["error"]` тут упав би з `TypeError` — саме тому
    розбір помилки в клієнта окремий.
    """
    client, _ = make_client(json_response(410, []))

    with pytest.raises(OfferGoneError) as excinfo:
        await client.get_offer(893603830)

    assert excinfo.value.offer_id == 893603830
    assert excinfo.value.status_code == 410
    assert excinfo.value.detail is None


async def test_missing_offer_is_not_the_same_as_gone(
    make_client: ClientFactory, liveness_states: dict[str, Any]
) -> None:
    """404 ≠ 410: 410 доводить, що оголошення було; 404 не доводить нічого (§7)."""
    client, _ = make_client(json_response(404, liveness_states["never existed (id=1)"]["body"]))

    with pytest.raises(OfferNotFoundError) as excinfo:
        await client.get_offer(1)

    assert not isinstance(excinfo.value, OfferGoneError)
    assert excinfo.value.detail == "Ad not found."


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"data": {"id": 1, "url": "https://olx.ua/1", "title": "Лот"}}, OfferLiveness.ACTIVE),
        (410, [], OfferLiveness.GONE),
        (404, {"error": {"detail": "Ad not found."}}, OfferLiveness.UNKNOWN),
    ],
)
async def test_check_offer_returns_state_instead_of_raising(
    make_client: ClientFactory, status: int, body: Any, expected: OfferLiveness
) -> None:
    """Для трекінгу зручніше значення, ніж три різні `except` (§7)."""
    client, _ = make_client(json_response(status, body))

    check = await client.check_offer(1)

    assert check.liveness is expected
    assert check.is_active is (expected is OfferLiveness.ACTIVE)
    assert (check.offer is not None) is (expected is OfferLiveness.ACTIVE)


# ──────────────────────────── помилки ────────────────────────────


async def test_403_is_a_loud_separate_error(
    make_client: ClientFactory, caplog: pytest.LogCaptureFixture
) -> None:
    """403 — це «нас ріже WAF», а не «щось пішло не так»: окремий тип і ERROR у лог."""
    client, fake = make_client(httpx.Response(403, text="<html>Request blocked</html>"))

    with caplog.at_level("ERROR"), pytest.raises(OlxBlockedError) as excinfo:
        await client.search(PARAMS)

    assert "403" in caplog.text
    assert "HTTP/1.1" in str(excinfo.value) or "HTTP/2" in str(excinfo.value)
    # Повторювати 403 немає сенсу: той самий клієнт отримає той самий результат,
    # а зайві запити лише псують репутацію IP.
    assert fake.calls == 1


async def test_400_is_not_retried(make_client: ClientFactory, no_sleep: list[float]) -> None:
    """Єдине, що OLX справді валідує, — `category_id` та межі `offset` (§3.2)."""
    body = {"error": {"status": 400, "detail": "Category 1953 does not exist"}}
    client, fake = make_client(json_response(400, body))

    with pytest.raises(OlxBadRequestError) as excinfo:
        await client.search(PARAMS)

    assert excinfo.value.detail == "Category 1953 does not exist"
    assert fake.calls == 1
    assert no_sleep == []


async def test_5xx_is_retried_and_then_succeeds(
    make_client: ClientFactory, no_sleep: list[float], search_response: dict[str, Any]
) -> None:
    client, fake = make_client(
        [
            httpx.Response(503, text="upstream down"),
            httpx.Response(502, text="bad gateway"),
            json_response(200, search_response),
        ],
        max_retries=3,
    )

    page = await client.search(PARAMS, limit=25)

    assert page.total_elements == 1000
    assert fake.calls == 3
    # Бекоф експоненційний: кожна наступна пауза не менша за попередню.
    assert len(no_sleep) == 2
    assert no_sleep[0] <= no_sleep[1]


async def test_5xx_gives_up_after_max_retries(
    make_client: ClientFactory, no_sleep: list[float]
) -> None:
    client, fake = make_client(httpx.Response(500, text="boom"), max_retries=2)

    with pytest.raises(OlxServerError):
        await client.search(PARAMS)

    assert fake.calls == 3  # перша спроба + два ретраї


async def test_429_is_retried_and_respects_retry_after(
    make_client: ClientFactory, no_sleep: list[float], search_response: dict[str, Any]
) -> None:
    """Заголовка `Retry-After` розвідка не бачила (§2.4), але якщо він є — він головний."""
    client, fake = make_client(
        [
            httpx.Response(429, text="slow down", headers={"Retry-After": "7"}),
            json_response(200, search_response),
        ],
        max_retries=2,
    )

    await client.search(PARAMS, limit=25)

    assert fake.calls == 2
    assert no_sleep == [7.0]


async def test_429_that_never_clears_raises_rate_limit_error(
    make_client: ClientFactory, no_sleep: list[float]
) -> None:
    client, _ = make_client(httpx.Response(429, text="slow down"), max_retries=1)

    with pytest.raises(OlxRateLimitError):
        await client.search(PARAMS)


async def test_network_failure_is_retried_then_reported(
    make_client: ClientFactory, no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Обрив і таймаут — теж тимчасові збої, але після ретраїв мають бути видні."""
    client, _ = make_client(json_response(200, {"data": []}), max_retries=2)
    attempts = 0

    async def always_fail(*_args: Any, **_kwargs: Any) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectTimeout("не достукалися")

    monkeypatch.setattr(client._client, "request", always_fail)

    with pytest.raises(OlxTransportError):
        await client.search(PARAMS)

    assert attempts == 3


async def test_client_counts_its_own_requests_and_retries(
    make_client: ClientFactory, no_sleep: list[float], search_response: dict[str, Any]
) -> None:
    """Лічильники — рівно те, що потім лягає в `poll_runs` (мета М0).

    Клієнт їх лише накопичує: ні на паузи, ні на ретраї вони не впливають.
    """
    client, _ = make_client(
        [httpx.Response(503, text="upstream down"), json_response(200, search_response)],
        max_retries=3,
    )

    await client.search(PARAMS)

    assert client.stats == OlxRequestStats(requests=2, blocked=0, retries=1)


async def test_blocked_requests_are_counted_apart(make_client: ClientFactory) -> None:
    """403 — окреме число, а не пошук підрядка в тексті помилки."""
    client, _ = make_client(httpx.Response(403, text="denied"))

    with pytest.raises(OlxBlockedError):
        await client.search(PARAMS)

    assert client.stats == OlxRequestStats(requests=1, blocked=1, retries=0)


async def test_stats_are_a_snapshot_not_a_stream(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Два зрізи навколо проходу дають ціну саме цього проходу."""
    client, _ = make_client(json_response(200, search_response))

    await client.search(PARAMS)
    before = client.stats
    await client.search(PARAMS)

    assert client.stats.since(before) == OlxRequestStats(requests=1, blocked=0, retries=0)


async def test_non_json_body_is_a_parse_error(make_client: ClientFactory) -> None:
    """200 з HTML замість JSON — теж зміна поведінки, про яку треба знати."""
    client, _ = make_client(httpx.Response(200, text="<html>maintenance</html>"))

    with pytest.raises(OlxParseError, match="не JSON"):
        await client.search(PARAMS)


# ──────────────────────────── ввічливість ────────────────────────────


async def test_minimum_pause_between_requests(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Реальний ліміт OLX невідомий (§2.4), тож пауза тримається на рівні клієнта."""
    interval = 0.05
    client, fake = make_client(json_response(200, search_response), min_request_interval=interval)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await client.search(PARAMS, limit=25)
    await client.search(PARAMS, limit=25)
    elapsed = loop.time() - started

    assert fake.calls == 2
    assert elapsed >= interval


async def test_pause_is_shared_between_concurrent_calls(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Дві паралельні корутини не мають перетворитися на подвійну частоту."""
    interval = 0.05
    client, _ = make_client(json_response(200, search_response), min_request_interval=interval)

    loop = asyncio.get_running_loop()
    started = loop.time()
    await asyncio.gather(
        client.search(PARAMS, limit=25),
        client.search(PARAMS, limit=25),
        client.search(PARAMS, limit=25),
    )
    elapsed = loop.time() - started

    assert elapsed >= interval * 2


# ──────────────────────────── пагінація ────────────────────────────


async def test_iter_search_stops_when_predicate_says_so(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Предикат — єдина причина читати далі; логіка «поки id невідомий» буде в хвилі 3."""
    client, fake = make_client(json_response(200, search_response))
    asked_about: list[int] = []

    def should_continue(page: SearchPage) -> bool:
        asked_about.append(page.offset)
        return len(asked_about) < 2

    pages = [page async for page in client.iter_search(PARAMS, should_continue=should_continue)]

    # Предикат бачить кожну прочитану сторінку і зупиняє читання на другій.
    assert asked_about == [0, 50]
    assert [page.offset for page in pages] == [0, 50]
    assert [request.url.params["offset"] for request in fake.requests] == ["0", "50"]


async def test_iter_search_accepts_async_predicate(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Наступна задача питатиме БД — предикат має вміти бути асинхронним (§6.4)."""
    client, _ = make_client(json_response(200, search_response))
    seen: list[int] = []

    async def should_continue(page: SearchPage) -> bool:
        await asyncio.sleep(0)
        seen.append(page.offset)
        return len(seen) < 2

    pages = [page async for page in client.iter_search(PARAMS, should_continue=should_continue)]

    assert [page.offset for page in pages] == [0, 50]


async def test_iter_search_respects_max_pages(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """Стеля за кількістю сторінок — щоб предикат «завжди далі» не читав усе."""
    client, fake = make_client(json_response(200, search_response))

    pages = [
        page
        async for page in client.iter_search(
            PARAMS, should_continue=lambda _page: True, max_pages=2
        )
    ]

    assert len(pages) == 2
    assert fake.calls == 2


async def test_iter_search_stops_at_the_offset_ceiling(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """`offset` > 1000 → 400 від OLX (§3.3): у стелю впираємося самі, без запиту."""
    client, fake = make_client(json_response(200, search_response))

    pages = [
        page
        async for page in client.iter_search(
            PARAMS,
            should_continue=lambda _page: True,
            limit=MAX_LIMIT,
            offset=MAX_OFFSET - MAX_LIMIT,
            max_pages=10,
        )
    ]

    assert [page.offset for page in pages] == [MAX_OFFSET - MAX_LIMIT, MAX_OFFSET]
    assert fake.calls == 2


async def test_iter_search_stops_without_next_link(
    make_client: ClientFactory, search_response: dict[str, Any]
) -> None:
    """`links.next` зникає на кінці видачі — це найдешевший сигнал зупинки (§8.7)."""
    last_page = {**search_response, "links": {"self": {"href": "https://olx.test"}}}
    client, fake = make_client(json_response(200, last_page))

    pages = [page async for page in client.iter_search(PARAMS, should_continue=lambda _p: True)]

    assert len(pages) == 1
    assert fake.calls == 1


async def test_iter_search_stops_on_empty_page(make_client: ClientFactory) -> None:
    empty = {"data": [], "metadata": {}, "links": {"next": {"href": "https://olx.test/next"}}}
    client, fake = make_client(json_response(200, empty))

    pages = [page async for page in client.iter_search(PARAMS, should_continue=lambda _p: True)]

    assert len(pages) == 1
    assert fake.calls == 1
