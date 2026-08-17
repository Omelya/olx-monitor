"""`/dictionaries/*`: доступ, кеш і поведінка, коли OLX мовчить.

Мережі немає: у справжній `OlxClient` підставляється `httpx.MockTransport`,
тобто перевіряється весь ланцюг «маршрут → сервіс → клієнт», а не його
спрощена копія. Redis — `fakeredis`, зі справжньою семантикою TTL.

Головне, що тут перевіряється, — **деградація**. Довідники змінюються раз на
місяці, і форма фільтра не має лежати через те, що чужий сервіс не відповів:
спочатку протухлий кеш, потім закомічений снімок, і лише коли немає нічого —
503 із зрозумілим кодом, на який фронтенд вмикає ручне введення id.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from httpx import AsyncClient

from app.api.deps import get_dictionary_service
from app.main import app
from app.olx import OlxClient
from app.olx import snapshots as snapshot_files
from app.services.dictionaries import DictionaryService, cache_key
from tests.conftest import auth_headers, create_user_with_tokens, error_code

REGIONS = [
    {"id": 13, "name": "Івано-Франківська область", "normalized_name": "if"},
    {"id": 25, "name": "Київська область", "normalized_name": "ko"},
    {"id": 24, "name": "Вінницька область", "normalized_name": "vin"},
]
CITIES = [
    {"id": 268, "name": "Київ", "normalized_name": "kiev", "has_districts": True},
    {"id": 60, "name": "Біла Церква", "normalized_name": "belayatserkov", "has_districts": False},
]
DISTRICTS = [
    {"id": 1, "city_id": 268, "name": "Голосіївський"},
    {"id": 17, "city_id": 268, "name": "Солом'янський"},
]
CATEGORY_TREE = {
    "37": {"id": 37, "parentId": 0, "level": 1, "name": "Електроніка"},
    "85": {"id": 85, "parentId": 37, "level": 2, "name": "Смартфони"},
}

#: Категорії з описом фільтрів. Дві з них — сестри (BMW і Ford): **імена
#: фільтрів у них однакові, а значення різні**, і саме тому опис кешується на
#: вузол, а не на піддерево (§4.3.6).
HOUSES = 1602
BMW = 973
FORD = 1009
#: «Оренда та прокат» — ключа `filters` у `metadata` немає взагалі.
WITHOUT_FILTERS = 3428

CATEGORY_FILTERS: dict[int, list[dict[str, Any]]] = {
    HOUSES: [
        # Пустишка, яку OLX оголошує в кожній категорії з ціною: сюди дійти не має.
        {"name": "filter_enum_price", "type": "price", "label": "Цена"},
        {"name": "filter_float_price", "type": "price", "label": "Цена"},
        {
            "name": "filter_float_total_area",
            "type": "input",
            "label": "Общая площадь",
            "unit": "м²",
            "constraints": {"type": "float"},
            "option": {"ranges": [20, 30, 40]},
        },
        {
            "name": "filter_enum_heating",
            "type": "select",
            "label": "Отопление",
            "values": [{"value": "centralized", "label": "Централизованное"}],
        },
        # Прапорець: масиву не приймає взагалі (`filter_bool_x[0]=1` → 400, §3.5.5).
        {"name": "filter_bool_commission", "type": "checkbox", "label": "Без комиссии"},
    ],
    BMW: [
        {
            "name": "filter_enum_model",
            "type": "select",
            "label": "Модель",
            "values": [{"value": "x5", "label": "X5"}],
        }
    ],
    FORD: [
        {
            "name": "filter_enum_model",
            "type": "select",
            "label": "Модель",
            "values": [{"value": "focus", "label": "Focus"}],
        }
    ],
}


def olx_page(state: dict[str, Any]) -> str:
    """HTML з двічі закодованим `__PRERENDERED_STATE__` — як віддає OLX (§5)."""
    return (
        "<script>window.__PRERENDERED_STATE__ = "
        f"{json.dumps(json.dumps(state, ensure_ascii=False))};</script>"
    )


def category_filters_response(request: httpx.Request) -> httpx.Response:
    """`/offers/?return_filters=true` — опис фільтрів однієї категорії.

    Поводиться як справжній OLX у трьох випадках, які нас і цікавлять:
    категорія з фільтрами, категорія **без ключа** `filters` у `metadata` і
    неіснуюча категорія (400 — єдиний параметр, який OLX валідує строго).
    """
    category_id = int(request.url.params["category_id"])
    if category_id not in CATEGORY_FILTERS and category_id != WITHOUT_FILTERS:
        return httpx.Response(
            400, json={"error": {"detail": f"Category {category_id} does not exist"}}
        )

    metadata: dict[str, Any] = {"visible_total_count": 100}
    if category_id in CATEGORY_FILTERS:
        metadata["filters"] = CATEGORY_FILTERS[category_id]
    return httpx.Response(200, json={"data": [], "metadata": metadata, "links": {}})


def working_olx() -> httpx.MockTransport:
    """OLX, який відповідає на всі п'ять запитів довідників."""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/offers/"):
            return category_filters_response(request)
        if path.endswith("/cities/"):
            return httpx.Response(200, json={"data": CITIES})
        if path.endswith("/districts/"):
            return httpx.Response(200, json={"data": DISTRICTS})
        if path.endswith("/regions/"):
            return httpx.Response(200, json={"data": REGIONS})
        return httpx.Response(200, text=olx_page({"categories": {"list": CATEGORY_TREE}}))

    return httpx.MockTransport(handle)


def broken_olx() -> httpx.MockTransport:
    """OLX, до якого не достукатися. Найчастіший реальний збій — саме мережевий."""

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("OLX недоступний", request=request)

    return httpx.MockTransport(handle)


class Olx:
    """Підставний OLX плюс лічильник походів — щоб бачити, чи спрацював кеш."""

    def __init__(self, transport: httpx.MockTransport) -> None:
        self.transport = transport
        self.calls = 0

    def factory(self) -> OlxClient:
        self.calls += 1
        return OlxClient(
            base_url="https://olx.test",
            transport=self.transport,
            min_request_interval=0,
            # Ретраї з бекофом додали б тестам 7 секунд сну на кожен збій, а
            # перевіряються вони окремо, у tests/olx/test_client.py.
            max_retries=0,
        )


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    """Свій Redis на кожен тест — інакше кеш «протікав» би між ними."""
    fake = FakeRedis(decode_responses=True)
    yield fake
    await fake.aclose()


@pytest.fixture
def use_olx(redis: FakeRedis) -> Callable[[httpx.MockTransport], Olx]:
    """Підмінити довідниковий сервіс на такий, що ходить у підставний OLX."""

    def override(transport: httpx.MockTransport) -> Olx:
        olx = Olx(transport)
        app.dependency_overrides[get_dictionary_service] = lambda: DictionaryService(
            redis, olx.factory
        )
        return olx

    return override


@pytest.fixture
async def token(client: AsyncClient) -> str:
    tokens = await create_user_with_tokens(client, "dictionaries@example.com")
    return tokens["access_token"]


# ─────────────────────────────── доступ ───────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/dictionaries/regions",
        "/dictionaries/regions/25/cities",
        "/dictionaries/cities/268/districts",
        "/dictionaries/categories",
        "/dictionaries/categories/1602/filters",
    ],
)
async def test_dictionaries_require_authentication(client: AsyncClient, path: str) -> None:
    """Дані публічні, але відкритий проксі до чужого API — ні.

    Без автентифікації будь-хто ганяв би трафік в OLX з наших IP.
    """
    response = await client.get(path)

    assert response.status_code == 401
    assert error_code(response) == "unauthorized"


# ──────────────────────────────── кеш ────────────────────────────────


async def test_regions_are_fetched_once_and_then_served_from_cache(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    olx = use_olx(working_olx())

    first = await client.get("/dictionaries/regions", headers=auth_headers(token))
    second = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert first.json()["source"] == "olx"
    assert second.json()["source"] == "cache"
    assert olx.calls == 1, "другий запит мав узяти дані з кешу, а не піти в OLX"
    assert second.json()["items"] == first.json()["items"]


async def test_regions_are_sorted_by_ukrainian_alphabet(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """`і` за кодом символу йде перед `а` — без власного порядку список виглядав би дивно."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert [item["name"] for item in response.json()["items"]] == [
        "Вінницька область",
        "Івано-Франківська область",
        "Київська область",
    ]


async def test_cities_keep_has_districts_flag(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Форма показує селект районів лише там, де вони є, — саме за цим прапорцем."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))
    cities = {item["name"]: item["has_districts"] for item in response.json()["items"]}

    assert cities == {"Біла Церква": False, "Київ": True}


async def test_categories_arrive_as_a_flat_tree(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Дерево — плоский список із `parent_id`; корінь має `parent_id: null`."""
    use_olx(working_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))
    items = {item["id"]: item for item in response.json()["items"]}

    assert items[37]["parent_id"] is None
    assert items[85]["parent_id"] == 37
    assert items[85]["name"] == "Смартфони"


# ─────────────────────────── фільтри категорій ───────────────────────────


async def test_category_filters_are_ready_for_the_form(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Опис приходить нормалізованим: `kind`, `value_type`, одиниця, значення.

    Форма не має знати ні про сирі типи OLX, ні про те, що `filter_enum_price`
    оголошений, але не фільтрує, — це знання лишається на бекенді.
    """
    use_olx(working_olx())

    response = await client.get(
        f"/dictionaries/categories/{HOUSES}/filters", headers=auth_headers(token)
    )
    body = response.json()
    items = {item["name"]: item for item in body["items"]}

    assert response.status_code == 200
    assert body["source"] == "olx"
    assert body["category_id"] == HOUSES

    assert "filter_enum_price" not in items, "пустишка не має дійти до форми"
    assert items["filter_float_price"]["kind"] == "range"

    area = items["filter_float_total_area"]
    assert area["kind"] == "range"
    assert area["value_type"] == "float"
    assert area["unit"] == "м²"
    # Роки й площі лишаються цілими: `1930.0` у полі форми виглядав би збоєм.
    assert area["suggested_ranges"] == [20, 30, 40]

    heating = items["filter_enum_heating"]
    assert heating["kind"] == "select"
    # `label` — як прийшло від OLX, `label_uk` — наш переклад. Форма показує
    # `label_uk ?? label`; сире значення лишається, щоб було з чим звірятися.
    assert heating["label"] == "Отопление"
    assert heating["label_uk"] == "Опалення"
    assert heating["values"] == [
        {"value": "centralized", "label": "Централизованное", "label_uk": "Централізоване"}
    ]


async def test_form_hints_reach_the_client(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """`multiple` і `form_provided` доходять до JSON — з них будується форма.

    Обидві ознаки не виводяться з решти відповіді, тому мають бути в ній явно:
    `multiple` — бо «select» у OLX означає вигляд контролу, а не арність
    параметра (§3.5.3), `form_provided` — бо ціна у формі вже є окремими
    полями `price_from`/`price_to` і намалювати її вдруге було б помилкою.
    """
    use_olx(working_olx())

    response = await client.get(
        f"/dictionaries/categories/{HOUSES}/filters", headers=auth_headers(token)
    )
    items = {item["name"]: item for item in response.json()["items"]}

    assert items["filter_enum_heating"]["multiple"] is True
    assert items["filter_float_total_area"]["multiple"] is False
    assert items["filter_bool_commission"]["multiple"] is False

    price = items["filter_float_price"]
    assert price["form_provided"] is True
    assert items["filter_float_total_area"]["form_provided"] is False


async def test_labels_degrade_to_the_olx_original_when_untranslated(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """`label_uk ?? label`: є переклад — українською, немає — оригінал, і ніщо не падає.

    Українських лейблів від OLX не існує — 13 способів перевірено, сторінки
    `/uk/` і `/ru/` віддають байт у байт однакове (§4.3.5). Словник наш і
    свідомо неповний, тож «перекладу немає» — штатний стан, а не збій: фільтр
    російською кращий за відсутній.
    """
    use_olx(working_olx())

    response = await client.get(
        f"/dictionaries/categories/{HOUSES}/filters", headers=auth_headers(token)
    )
    items = {item["name"]: item for item in response.json()["items"]}

    assert response.status_code == 200

    # Є в словнику — приходить українською, і `label` при цьому не підмінений.
    area = items["filter_float_total_area"]
    assert (area["label"], area["label_uk"]) == ("Общая площадь", "Загальна площа")

    # Лейбл, який OLX уже віддав українською, теж має свій рядок у словнику:
    # мова змішана й непередбачувана, тож покладатися на неї не можна.
    assert items["filter_float_price"]["label_uk"] == "Ціна"


async def test_untranslated_label_is_null_not_missing(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Фільтр, якого в словнику немає взагалі, приходить із `label_uk: null`.

    Саме `null`, а не відсутнє поле: згенерований TypeScript-клієнт очікує
    ключ, і `label_uk ?? label` на його боці має спрацювати без перевірок.
    """

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [],
                "metadata": {
                    "filters": [
                        {
                            "name": "filter_enum_totally_new_thing",
                            "type": "select",
                            "label": "Совершенно новый фильтр",
                            "values": [{"value": "whatever", "label": "Что-то"}],
                        }
                    ]
                },
                "links": {},
            },
        )

    use_olx(httpx.MockTransport(handle))

    response = await client.get(
        f"/dictionaries/categories/{HOUSES}/filters", headers=auth_headers(token)
    )
    (item,) = response.json()["items"]

    assert response.status_code == 200
    assert item["label"] == "Совершенно новый фильтр"
    assert item["label_uk"] is None
    assert item["values"] == [{"value": "whatever", "label": "Что-то", "label_uk": None}]


async def test_sibling_categories_are_cached_separately(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Кешується **вузол**, а не піддерево — інакше Ford показував би моделі BMW.

    Найдорожча помилка цієї задачі, і вона мовчазна: імена фільтрів у сестер
    однакові, тож підміна помітна лише за значеннями (§4.3.6).
    """
    olx = use_olx(working_olx())

    bmw = await client.get(f"/dictionaries/categories/{BMW}/filters", headers=auth_headers(token))
    ford = await client.get(f"/dictionaries/categories/{FORD}/filters", headers=auth_headers(token))
    bmw_again = await client.get(
        f"/dictionaries/categories/{BMW}/filters", headers=auth_headers(token)
    )

    def models(response: httpx.Response) -> list[str]:
        (model,) = response.json()["items"]
        return [value["value"] for value in model["values"]]

    assert models(bmw) == ["x5"]
    assert models(ford) == ["focus"]
    assert olx.calls == 2, "кожна категорія має питатися окремо"

    assert bmw_again.json()["source"] == "cache"
    assert models(bmw_again) == ["x5"]
    assert olx.calls == 2, "третій запит мав узяти дані з кешу"


async def test_category_without_filters_is_an_empty_list_not_404(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """У «Оренди та прокату» ключа `filters` немає — і це нормальний стан.

    404 тут був би брехнею: категорія існує, просто додаткових полів у неї
    немає, і форма має показати звичайні поля, а не помилку.
    """
    use_olx(working_olx())

    response = await client.get(
        f"/dictionaries/categories/{WITHOUT_FILTERS}/filters", headers=auth_headers(token)
    )

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["source"] == "olx"


async def test_nonexistent_category_is_404_not_503(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """OLX сам валідує `category_id` строго — 400 від нього стає нашим 404.

    Віддати тут 503 означало б сказати «сервіс недоступний» тоді, коли він
    якраз відповів, і відповів осмислено.
    """
    use_olx(working_olx())

    response = await client.get(
        "/dictionaries/categories/999999/filters", headers=auth_headers(token)
    )

    assert response.status_code == 404
    assert error_code(response) == "not_found"


async def test_category_filters_id_must_be_positive(client: AsyncClient, token: str) -> None:
    response = await client.get("/dictionaries/categories/0/filters", headers=auth_headers(token))

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


# ───────────────────────────── деградація ─────────────────────────────


async def test_stale_cache_is_served_when_olx_is_down(
    client: AsyncClient,
    token: str,
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Протухлий довідник — погана відповідь. Порожній селект — гірша."""
    long_ago = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    await redis.set(
        cache_key("cities:25"),
        json.dumps({"fetched_at": long_ago, "items": CITIES}),
    )
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "stale_cache"
    assert [item["name"] for item in response.json()["items"]] == ["Біла Церква", "Київ"]


async def test_categories_fall_back_to_the_committed_snapshot(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Кеш порожній, OLX мовчить — лишається снімок у репозиторії.

    Це і є головна причина його існування: після `docker compose down -v` кеш
    порожній, і без снімка форма лишилася б узагалі без категорій.
    """
    use_olx(broken_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))
    body = response.json()

    assert response.status_code == 200
    assert body["source"] == "snapshot"
    # Снімок реальний, з OLX: 2202 вузли, 16 з них верхнього рівня.
    assert len(body["items"]) > 2000
    assert sum(1 for item in body["items"] if item["parent_id"] is None) == 16


async def test_regions_fall_back_to_the_committed_snapshot(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "snapshot"
    assert len(response.json()["items"]) == 25


async def test_cities_return_503_when_there_is_nothing_to_show(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Міст у снімку немає (29 798 записів), тож тут деградувати нікуди.

    Саме заради цього випадку у формі лишилося ручне введення id: 503 з
    машиночитним кодом — це сигнал перемкнутися на нього, а не тупик.
    """
    use_olx(broken_olx())

    response = await client.get("/dictionaries/regions/25/cities", headers=auth_headers(token))

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"


async def test_category_filters_serve_stale_cache_when_olx_is_down(
    client: AsyncClient,
    token: str,
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Протухлий опис фільтрів кращий за форму без половини полів.

    Записи тут параметризовані категорією, тож і протухає кожен окремо —
    рівно те, чого не дає снімок на 15 категорій.
    """
    long_ago = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    await redis.set(
        cache_key(f"category-filters:{BMW}"),
        json.dumps(
            {
                "fetched_at": long_ago,
                "items": [
                    {
                        "name": "filter_enum_model",
                        "label": "Модель",
                        "kind": "select",
                        "value_type": "string",
                        "values": [{"value": "x5", "label": "X5"}],
                    }
                ],
            }
        ),
    )
    use_olx(broken_olx())

    response = await client.get(
        f"/dictionaries/categories/{BMW}/filters", headers=auth_headers(token)
    )

    assert response.status_code == 200
    assert response.json()["source"] == "stale_cache"
    # `label_uk: null` — штатний стан: моделі авто в словнику немає й не буде,
    # перекладати «X5» нема чого. Форма покаже `label`.
    assert response.json()["items"][0]["values"] == [
        {"value": "x5", "label": "X5", "label_uk": None}
    ]


async def test_category_filters_fall_back_to_the_committed_snapshot(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Для популярних категорій резерв є — і це справжній зріз OLX із репозиторію."""
    use_olx(broken_olx())

    response = await client.get(
        f"/dictionaries/categories/{HOUSES}/filters", headers=auth_headers(token)
    )
    body = response.json()

    assert response.status_code == 200
    assert body["source"] == "snapshot"
    area = next(item for item in body["items"] if item["name"] == "filter_float_total_area")
    assert area["kind"] == "range"
    assert area["unit"] == "м²"


async def test_category_filters_outside_the_snapshot_return_503(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Снімок навмисно неповний — і для решти категорій це чесний 503, а не 500.

    Повний довідник коштував би 2202 запити й ~12 МБ у git (§4.3.7), тому для
    рідкісної категорії при мертвому OLX показати нічого. Головне, щоб це була
    передбачувана відмова з машиночитним кодом, як у міст.
    """
    assert BMW not in snapshot_files.SNAPSHOT_CATEGORY_IDS
    use_olx(broken_olx())

    response = await client.get(
        f"/dictionaries/categories/{BMW}/filters", headers=auth_headers(token)
    )

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"


async def test_snapshot_failure_does_not_become_500(
    client: AsyncClient,
    token: str,
    use_olx: Callable[[httpx.MockTransport], Olx],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Зіпсований снімок — це «немає резерву», а не аварія застосунку."""
    monkeypatch.setattr(snapshot_files, "load_categories", lambda: None)
    use_olx(broken_olx())

    response = await client.get("/dictionaries/categories", headers=auth_headers(token))

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"


async def test_broken_cache_entry_is_ignored_not_fatal(
    client: AsyncClient,
    token: str,
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Несумісний запис у кеші має призводити до походу в OLX, а не до 500."""
    await redis.set(cache_key("regions"), "{зовсім не json")
    use_olx(working_olx())

    response = await client.get("/dictionaries/regions", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["source"] == "olx"


async def test_districts_of_a_city_without_them_is_an_empty_list(
    client: AsyncClient, token: str, use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Порожній список — валідна відповідь: райони мають лише 13 міст із ~30 тисяч."""

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    use_olx(httpx.MockTransport(handle))

    response = await client.get("/dictionaries/cities/60/districts", headers=auth_headers(token))

    assert response.status_code == 200
    assert response.json()["items"] == []


async def test_city_id_must_be_positive(client: AsyncClient, token: str) -> None:
    """Межу перевіряє маршрут — щоб на явну дурницю не витрачався похід в OLX."""
    response = await client.get("/dictionaries/cities/0/districts", headers=auth_headers(token))

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
