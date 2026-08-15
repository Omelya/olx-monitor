"""Довідники OLX: пагінація міст, розбір гео і дерева категорій.

Мережі тут немає — у справжній `OlxClient` підставляється `httpx.MockTransport`
(див. `conftest.py`). Гео-фікстури — реальні відповіді з `dict-geo.json`,
дерево категорій — реальний зріз `__PRERENDERED_STATE__.categories.list`.

**Головний тест файлу — `test_fetch_cities_reads_the_whole_dictionary`.** Він
ловить рівно ту помилку, яка не має жодного зовнішнього прояву: без явного
`limit` OLX віддає 30 міст, форма виглядає робочою, і користувач просто не
знаходить свого міста. Фальшивий OLX тут поводиться як справжній — ріже за
`limit` і **ігнорує `offset`**.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.olx import (
    CITIES_MAX_PAGE_SIZE,
    CITIES_PAGE_SIZE,
    OlxClient,
    OlxParseError,
    extract_prerendered_state,
    parse_categories,
    parse_cities,
    parse_districts,
    parse_regions,
)
from app.olx.dictionaries import data_items
from tests.olx.conftest import FakeOlx, json_response, load_sample

ClientFactory = Callable[..., tuple[OlxClient, FakeOlx]]

#: Скільки міст «є» у фальшивого OLX за замовчуванням: більше за стартовий
#: `limit`, тож клієнт мусить піти на друге коло.
HUGE_REGION = CITIES_PAGE_SIZE + 137


# ──────────────────────────── фікстури ────────────────────────────


@pytest.fixture(scope="session")
def geo_endpoints() -> dict[str, Any]:
    """Реальні відповіді geo-encoder, збережені розвідкою."""
    payload: dict[str, Any] = load_sample("dict-geo")["endpoints"]
    return payload


@pytest.fixture(scope="session")
def category_list() -> dict[str, Any]:
    """`categories.list` як він лежить у HTML: словник id → вузол."""
    payload: dict[str, Any] = load_sample("html-prerendered-categories")["list"]
    return payload


def wrap_data(items: list[Any]) -> dict[str, Any]:
    """Гео-ендпоінти віддають рівно `{"data": [...]}` — без metadata і links."""
    return {"data": items}


def prerendered_html(state: dict[str, Any]) -> str:
    """HTML зі станом, закодованим **двічі** — точно як у OLX (§5).

    Саме подвійне кодування й ламає наївний `json.loads`, тому фікстура
    відтворює його, а не кладе готовий об'єкт.
    """
    return (
        "<!doctype html><html><body><script>"
        f"window.__PRERENDERED_STATE__ = {json.dumps(json.dumps(state, ensure_ascii=False))};"
        "window.__SOMETHING_ELSE__ = 1;</script></body></html>"
    )


def city_records(count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": 1000 + index,
            "name": f"Місто {index}",
            "normalized_name": f"misto-{index}",
            "county": "",
            "longitude": 30.0,
            "latitude": 50.0,
            "zoom": 12,
            "radius": 1,
            "has_districts": index == 0,
        }
        for index in range(count)
    ]


def paginating_olx(total: int) -> httpx.MockTransport:
    """Фальшивий OLX, який поводиться як справжній: ріже за `limit`, ігнорує `offset`.

    ⚠️ Ігнорування `offset` — не спрощення, а зафіксована поведінка OLX
    (`?limit=500&offset=1000` віддає ті самі перші 500 міст). Саме тому
    клієнт не має права гортати сторінками — і саме це перевіряють тести нижче.
    """
    everything = city_records(total)

    def handle(request: httpx.Request) -> httpx.Response:
        raw_limit = request.url.params.get("limit")
        limit = int(raw_limit) if raw_limit is not None else 30
        return httpx.Response(200, json=wrap_data(everything[:limit]))

    return httpx.MockTransport(handle)


# ──────────────────────── міста: обрізаний довідник ────────────────────────


async def test_fetch_cities_reads_the_whole_dictionary() -> None:
    """Довідник, обрізаний до 30 міст, виглядає цілком робочим — тому окремий тест.

    Без явного `limit` OLX віддає 30 записів, і жодної ознаки, що це не все,
    у відповіді немає: ні `metadata`, ні `links`. Користувач просто не
    знаходить свого міста й вважає, що сервіс поганий.
    """
    client = OlxClient(
        base_url="https://olx.test",
        transport=paginating_olx(HUGE_REGION),
        min_request_interval=0,
    )
    try:
        cities = await client.fetch_cities(25)
    finally:
        await client.aclose()

    assert len(cities) == HUGE_REGION, "довідник обрізано — форма мовчки втратила міста"
    assert len({city.id for city in cities}) == HUGE_REGION, "у довіднику є дублікати"


async def test_fetch_cities_always_sends_limit() -> None:
    """Перший же запит мусить нести `limit`: інакше повернеться дефолтних 30."""
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=wrap_data(city_records(12)))

    client = OlxClient(
        base_url="https://olx.test",
        transport=httpx.MockTransport(handle),
        min_request_interval=0,
    )
    try:
        await client.fetch_cities(25)
    finally:
        await client.aclose()

    assert len(requests) == 1, "неповна сторінка означає кінець довідника — другий запит зайвий"
    assert requests[0].url.params["limit"] == str(CITIES_PAGE_SIZE)


async def test_fetch_cities_never_paginates_by_offset() -> None:
    """`offset` в OLX не працює, тож гортати ним — це збирати дублікати.

    Перевірка навмисно про **запит**, а не про результат: якщо хтось додасть
    offset-пагінацію, дублікати вилізуть лише на реальних даних, а тут — одразу.
    """
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        limit = int(request.url.params.get("limit", 30))
        return httpx.Response(200, json=wrap_data(city_records(min(limit, HUGE_REGION))))

    client = OlxClient(
        base_url="https://olx.test",
        transport=httpx.MockTransport(handle),
        min_request_interval=0,
    )
    try:
        await client.fetch_cities(25)
    finally:
        await client.aclose()

    assert all("offset" not in request.url.params for request in requests)


async def test_fetch_cities_stops_at_the_ceiling() -> None:
    """Якщо сторінка повна завжди, подвоєння має впертися в стелю, а не крутитися вічно."""
    limits: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        limit = int(request.url.params["limit"])
        limits.append(limit)
        # OLX, який завжди віддає рівно стільки, скільки попросили.
        return httpx.Response(200, json=wrap_data(city_records(limit)))

    client = OlxClient(
        base_url="https://olx.test",
        transport=httpx.MockTransport(handle),
        min_request_interval=0,
    )
    try:
        cities = await client.fetch_cities(25)
    finally:
        await client.aclose()

    assert limits[0] == CITIES_PAGE_SIZE
    assert max(limits) <= CITIES_MAX_PAGE_SIZE
    assert len(cities) == CITIES_MAX_PAGE_SIZE


async def test_fetch_cities_rejects_bad_region_id() -> None:
    """Перевірка до запиту: витрачати похід у чужий API на явну дурницю не треба."""
    client = OlxClient(base_url="https://olx.test", transport=paginating_olx(3))
    try:
        with pytest.raises(ValueError, match="region_id"):
            await client.fetch_cities(0)
    finally:
        await client.aclose()


# ──────────────────────────── гео: розбір ────────────────────────────


async def test_fetch_regions_parses_real_response(
    make_client: ClientFactory, geo_endpoints: dict[str, Any]
) -> None:
    sample = geo_endpoints["/api/v1/geo-encoder/regions/"]
    client, fake = make_client(json_response(200, wrap_data(sample)))

    regions = await client.fetch_regions()

    assert fake.last_request.url.path == "/api/v1/geo-encoder/regions/"
    assert [region.name for region in regions] == [item["name"] for item in sample]
    assert regions[0].normalized_name == sample[0]["normalized_name"]


def test_parse_cities_keeps_has_districts(geo_endpoints: dict[str, Any]) -> None:
    """`has_districts` — єдине поле міста, крім id та назви, яке нам потрібне."""
    sample = geo_endpoints["/api/v1/geo-encoder/regions/25/cities/"]

    cities = parse_cities(sample)

    assert [city.id for city in cities] == [item["id"] for item in sample]
    assert all(city.has_districts is False for city in cities)


async def test_fetch_districts_parses_real_response(
    make_client: ClientFactory, geo_endpoints: dict[str, Any]
) -> None:
    sample = geo_endpoints["/api/v1/geo-encoder/cities/268/districts/"]
    client, fake = make_client(json_response(200, wrap_data(sample)))

    districts = await client.fetch_districts(268)

    assert fake.last_request.url.path == "/api/v1/geo-encoder/cities/268/districts/"
    assert {district.city_id for district in districts} == {268}
    assert "Голосіївський" in {district.name for district in districts}


def test_parse_skips_broken_records_but_not_the_whole_dictionary() -> None:
    """Одне зіпсоване місто не має коштувати всієї області.

    Але й мовчазний порожній список неприйнятний: порожній селект виглядає
    так само, як «у цій області немає міст».
    """
    parsed = parse_cities([{"id": 1, "name": "Київ"}, {"id": None, "name": "?"}, "сміття"])

    assert [city.name for city in parsed] == ["Київ"]

    with pytest.raises(OlxParseError, match="схема OLX змінилася"):
        parse_cities([{"нема": "нічого"}, {"теж": "нічого"}])


def test_data_items_rejects_response_without_data() -> None:
    with pytest.raises(OlxParseError, match="немає списку `data`"):
        data_items({"items": []}, what="області")


def test_parse_regions_accepts_empty_list() -> None:
    """Порожня відповідь — не привід падати: розбирати просто нічого."""
    assert parse_regions([]) == ()
    assert parse_districts([]) == ()


# ────────────────────────── категорії з HTML ──────────────────────────


async def test_fetch_categories_extracts_tree_from_html(
    make_client: ClientFactory, category_list: dict[str, Any]
) -> None:
    """Дерево є тільки в HTML — і тільки там назви категорій українською (§2.3, §4.2)."""
    html = prerendered_html({"listing": {}, "categories": {"list": category_list}})
    client, fake = make_client(httpx.Response(200, text=html))

    categories = await client.fetch_categories()

    assert fake.last_request.url.path == "/uk/list/"
    assert fake.last_request.headers["Accept"].startswith("text/html")
    assert len(categories) == len(category_list)
    assert "Нерухомість" in {category.name for category in categories}


def test_parse_categories_normalizes_root_parent(category_list: dict[str, Any]) -> None:
    """`parentId: 0` — це «немає батька», а не категорія з id 0."""
    categories = parse_categories(prerendered_html({"categories": {"list": category_list}}))

    assert all(category.parent_id is None for category in categories)
    assert {category.level for category in categories} == {1}


def test_parse_categories_reads_nested_levels() -> None:
    """Рівні й `parent_id` — це все, з чого клієнт відновлює дерево."""
    tree = {
        "37": {"id": 37, "parentId": 0, "level": 1, "name": "Електроніка"},
        "44": {"id": 44, "parentId": 37, "level": 2, "name": "Телефони та аксесуари"},
        "85": {"id": 85, "parentId": 44, "level": 3, "name": "Смартфони"},
    }

    categories = parse_categories(prerendered_html({"categories": {"list": tree}}))
    by_id = {category.id: category for category in categories}

    assert by_id[37].parent_id is None
    assert by_id[85].parent_id == 44
    assert by_id[85].level == 3


@pytest.mark.parametrize(
    ("html", "message"),
    [
        ("<html><body>нічого</body></html>", "немає __PRERENDERED_STATE__"),
        ("<script>window.__PRERENDERED_STATE__ = {не json};</script>", "не JSON"),
        ('<script>window.__PRERENDERED_STATE__ = "{}";</script>', "немає об'єкта `categories`"),
    ],
)
def test_parse_categories_fails_loudly(html: str, message: str) -> None:
    """Мовчазний порожній результат виглядав би як «в OLX більше немає категорій»."""
    with pytest.raises(OlxParseError, match=message):
        parse_categories(html)


def test_parse_categories_rejects_empty_tree() -> None:
    html = prerendered_html({"categories": {"list": {}}})

    with pytest.raises(OlxParseError, match="порожній"):
        parse_categories(html)


def test_extract_prerendered_state_handles_double_encoding() -> None:
    """Стан закодований двічі, і `raw_decode` сам знаходить кінець присвоєння."""
    state = extract_prerendered_state(prerendered_html({"listing": {"ads": []}}))

    assert state == {"listing": {"ads": []}}
