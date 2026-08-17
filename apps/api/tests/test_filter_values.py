"""Звірка значень `filter_enum_*` з довідником категорії — і українські лейбли.

Головне, що тут перевіряється, — **тиха відмова**. OLX на невідоме значення
enum відповідає `200` і порожньою видачею (`docs/olx-api/README.md`, §4.3.1),
тож без цієї звірки користувач зберіг би фільтр, побачив «усе гаразд» і не
отримав би жодного оголошення. Помилка, яку ніхто не бачить, — найгірший вид
відмови в цьому сервісі.

Друге за важливістю — **деградація**. Довідник може бути недоступний, і
збереження фільтра через це ламатися не повинно: падіння чужого API не має
блокувати наш CRUD (той самий fail-open, що вже застосований до denylist у
Redis, README, «Автентифікація»).

Мережі, як і в `test_dictionaries.py`, немає: у справжній `OlxClient`
підставляється `httpx.MockTransport`, тобто перевіряється весь ланцюг
«маршрут → валідатор → довідник → клієнт».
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
from app.services.dictionaries import DictionaryService, cache_key
from app.services.filter_values import _enum_values
from tests.conftest import auth_headers, create_user_with_tokens, error_code

#: «Продаж будинків» — категорія головного сценарію продукту. Опис узятий зі
#: справжньої відповіді OLX, лише вкорочений: тут важать не всі 22 фільтри, а
#: рівно ті, на яких видно кожне з трьох рішень.
HOUSES = 1602

HEATING_VALUES = [
    {"value": "centralized", "label": "Централизованное"},
    {"value": "solid_fuel", "label": "Твердотопливное"},
    {"value": "heat_pump", "label": "Тепловой насос"},
]


def category_filters(heating: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """Опис категорії 1602. `heating` підміняється, щоб зіграти «OLX прибрав значення»."""
    return [
        {
            "name": "filter_enum_heating",
            "type": "select",
            "label": "Отопление",
            "values": list(HEATING_VALUES if heating is None else heating),
        },
        {
            "name": "filter_enum_comfort",
            "type": "checkboxes",
            "label": "Комфорт",
            "values": [
                {"value": "garage", "label": "Гараж"},
                {"value": "terrace", "label": "Тераса"},
            ],
        },
        # `text`: OLX шукає за підрядком, допустимого переліку не існує.
        {"name": "filter_enum_vin_number", "type": "input", "label": "VIN номер"},
        {
            "name": "filter_float_total_area",
            "type": "input",
            "label": "Общая площадь",
            "unit": "м²",
            "constraints": {"type": "float"},
        },
    ]


def working_olx(heating: list[dict[str, str]] | None = None) -> httpx.MockTransport:
    """OLX, який відповідає описом категорії 1602 і 400-ю на будь-яку іншу."""
    filters = category_filters(heating)

    def handle(request: httpx.Request) -> httpx.Response:
        category_id = int(request.url.params["category_id"])
        if category_id != HOUSES:
            return httpx.Response(
                400, json={"error": {"detail": f"Category {category_id} does not exist"}}
            )
        return httpx.Response(
            200,
            json={
                "data": [],
                "metadata": {"visible_total_count": 100, "filters": filters},
                "links": {},
            },
        )

    return httpx.MockTransport(handle)


def broken_olx() -> httpx.MockTransport:
    """OLX, до якого не достукатися — і кеш при цьому порожній."""

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("OLX недоступний", request=request)

    return httpx.MockTransport(handle)


class Olx:
    """Підставний OLX плюс лічильник походів."""

    def __init__(self, transport: httpx.MockTransport) -> None:
        self.transport = transport
        self.calls = 0

    def factory(self) -> OlxClient:
        self.calls += 1
        return OlxClient(
            base_url="https://olx.test",
            transport=self.transport,
            min_request_interval=0,
            max_retries=0,
        )


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    fake = FakeRedis(decode_responses=True)
    yield fake
    await fake.aclose()


@pytest.fixture
def use_olx(redis: FakeRedis) -> Callable[[httpx.MockTransport], Olx]:
    """Підмінити довідниковий сервіс — його ж бачить і валідатор значень."""

    def override(transport: httpx.MockTransport) -> Olx:
        olx = Olx(transport)
        app.dependency_overrides[get_dictionary_service] = lambda: DictionaryService(
            redis, olx.factory
        )
        return olx

    return override


@pytest.fixture
async def headers(client: AsyncClient) -> dict[str, str]:
    tokens = await create_user_with_tokens(client, "filter-values@example.com")
    return auth_headers(tokens["access_token"])


def payload(**params: object) -> dict[str, object]:
    """Тіло `POST /filters` з категорією, у якої є довідник."""
    return {
        "name": "Будинок з опаленням",
        "params": {"category_id": HOUSES, **params},
        "check_interval_seconds": 300,
    }


def _details(response: httpx.Response) -> list[dict[str, Any]]:
    return list(response.json()["error"]["details"])


# ─────────────────────── збереження: валідне значення ───────────────────────


async def test_known_value_is_accepted(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    use_olx(working_olx())

    response = await client.post(
        "/filters", json=payload(filter_enum_heating=["centralized"]), headers=headers
    )

    assert response.status_code == 201, response.text
    assert response.json()["params"]["filter_enum_heating"] == ["centralized"]
    assert response.json()["warnings"] == []


def test_indexed_form_is_checked_under_the_same_filter() -> None:
    """`filter_enum_heating[0]` — це той самий фільтр, що й без індексу.

    Індекс — спосіб передати список (`app/olx/params.py` генерує саме таку
    форму зі списку), а не інший фільтр. Не знявши його, звірка не знайшла б
    фільтр у довіднику й мовчки пропустила б **будь-яке** значення — тобто
    індексована форма стала б дірою рівно там, де перевірка найпотрібніша.

    Тут перевіряється саме зняття індексу — на рівні функції, бо на цьому рівні
    видно всі три форми ключа одразу. Що індексований ключ доходить до звірки
    **через HTTP**, перевіряє `test_indexed_form_is_rejected_over_http`: одного
    тесту на рівні функції мало, бо між ним і мережею стоїть `_EXTRA_KEY_RE`.
    """
    extra = {
        "filter_enum_heating[0]": "solid_fuel",
        "filter_enum_comfort[12]": ["garage"],
        "filter_enum_state": "used",
    }

    assert _enum_values(extra) == [
        ("filter_enum_heating[0]", "filter_enum_heating", ("solid_fuel",)),
        ("filter_enum_comfort[12]", "filter_enum_comfort", ("garage",)),
        ("filter_enum_state", "filter_enum_state", ("used",)),
    ]


def test_only_enum_keys_reach_the_check() -> None:
    """`filter_float_*` і `filter_bool_*` переліку допустимих значень не мають.

    У `float` це діапазон (будь-яке число), у `bool` — `=1`, а `values` від OLX
    там описує лейбл прапорця, а не значення параметра
    (`app/olx/category_filters.py`). Звіряти з ним означало б відхиляти
    правильні запити.
    """
    extra = {
        "filter_float_total_area:from": 50,
        "filter_bool_commission": 1,
        "filter_enum_heating": ["centralized"],
    }

    assert [name for _, name, _ in _enum_values(extra)] == ["filter_enum_heating"]


async def test_multiselect_checks_every_value(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Один поганий елемент списку не має «сховатися» за хорошими сусідами."""
    use_olx(working_olx())

    response = await client.post(
        "/filters",
        json=payload(filter_enum_comfort=["garage", "helipad", "terrace"]),
        headers=headers,
    )

    assert response.status_code == 422
    assert "helipad" in _details(response)[0]["message"]


@pytest.mark.parametrize(
    "params",
    [
        {"filter_enum_vin_number": "WVWZZZ"},
        {"filter_float_total_area:from": 50},
    ],
    ids=["text — пошук за підрядком", "range — числовий діапазон"],
)
async def test_non_enum_filters_are_not_checked_against_values(
    client: AsyncClient,
    headers: dict[str, str],
    use_olx: Callable[[httpx.MockTransport], Olx],
    params: dict[str, object],
) -> None:
    """У `text` і `range` переліку допустимих значень не існує.

    `filter_enum_vin_number` має префікс `enum`, але `type: "input"` — це
    текстове поле, і звіряти введений VIN із переліком означало б відхиляти
    будь-який реальний VIN.
    """
    use_olx(working_olx())

    response = await client.post("/filters", json=payload(**params), headers=headers)

    assert response.status_code == 201, response.text


async def test_unknown_filter_name_is_left_to_olx(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Фільтра немає в довіднику — це не «значення невірне».

    Наш довідник обмежений (снімок на 15 категорій), а набір фільтрів
    накопичується вниз по дереву. Відхиляти тут означало б ламати робочі
    фільтри через дірку у **власному** резерві; існування фільтра однаково
    перевірить сам OLX своєю 400-ю (§4.3.1).
    """
    use_olx(working_olx())

    response = await client.post(
        "/filters", json=payload(filter_enum_unknown_thing=["whatever"]), headers=headers
    )

    assert response.status_code == 201, response.text


async def test_filter_without_category_is_not_checked(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Без `category_id` звіряти нема з чим: значення визначає саме категорія."""
    olx = use_olx(working_olx())

    response = await client.post(
        "/filters",
        json={
            "name": "Без категорії",
            "params": {"query": "будинок", "filter_enum_heating": ["diezel"]},
            "check_interval_seconds": 300,
        },
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert olx.calls == 0, "без категорії в довідник ходити нема сенсу"


# ──────────────────── збереження: невідоме значення → 422 ────────────────────


async def test_unknown_value_is_rejected_with_a_machine_readable_code(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Головний тест задачі: мовчазний нуль перетворюється на видиму помилку."""
    use_olx(working_olx())

    response = await client.post(
        "/filters", json=payload(filter_enum_heating=["diezel"]), headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    detail = _details(response)[0]
    assert detail["field"] == "params.filter_enum_heating"
    # Перелік допустимих — щоб користувач міг виправитися, не читаючи довідник.
    assert "diezel" in detail["message"]
    assert "Централізоване" in detail["message"], "варіанти показуємо українською"


async def test_indexed_form_is_rejected_over_http(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Той самий 422 — але для індексованої форми ключа й через мережу.

    Індекс `[N]` — це наш власний спосіб передати список
    (`app/olx/params.py::_indexed`), тож саме таку форму ми й отримуємо назад
    від будь-якого клієнта, який один раз прочитав `params`. Дорогою до звірки
    ключ проходить `FilterParams._EXTRA_KEY_RE`, і поки регулярка індекс не
    знала, `POST /filters` відхиляв такий ключ **раніше** — тобто перевірка
    значень для нього ніколи не працювала, хоч сама й уміла знімати індекс.

    Тому це не дублікат `test_indexed_form_is_checked_under_the_same_filter`:
    той тест перевіряє зняття індексу, цей — що між HTTP і зняттям індексу
    більше немає нічого, що ковтне ключ по дорозі.
    """
    use_olx(working_olx())

    response = await client.post(
        "/filters", json=payload(**{"filter_enum_heating[0]": "diezel"}), headers=headers
    )

    assert response.status_code == 422, response.text
    assert error_code(response) == "validation_error"
    detail = _details(response)[0]
    # Ключ у помилці — рівно той, який задав користувач: інакше форма не знайде,
    # під яким полем її показати.
    assert detail["field"] == "params.filter_enum_heating[0]"
    assert "diezel" in detail["message"]
    assert "Централізоване" in detail["message"], "варіанти показуємо українською"


async def test_rejected_filter_is_not_stored(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """422 має означати «не збережено», а не «збережено й поскаржилися»."""
    use_olx(working_olx())

    await client.post("/filters", json=payload(filter_enum_heating=["diezel"]), headers=headers)
    listed = await client.get("/filters", headers=headers)

    assert listed.json() == []


async def test_update_checks_values_too(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """PUT замінює `params` цілком — тобто це такий самий запис, як POST."""
    use_olx(working_olx())
    created = await client.post(
        "/filters", json=payload(filter_enum_heating=["centralized"]), headers=headers
    )
    filter_id = created.json()["id"]

    response = await client.put(
        f"/filters/{filter_id}", json=payload(filter_enum_heating=["diezel"]), headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


# ────────────────── деградація: довідник недоступний → пропуск ──────────────────


async def test_saving_works_when_the_dictionary_is_unavailable(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Падіння чужого API не має блокувати наш CRUD.

    Категорії 1602 немає в тестовому снімку? Є — тому тут узята категорія,
    якої в снімку немає, і кеш порожній: довідник недоступний **насправді**,
    без жодного резерву. Значення при цьому завідомо невірне, і воно
    проходить: fail-open — це рішення, а не недогляд (README, «Автентифікація»).
    """
    use_olx(broken_olx())

    response = await client.post(
        "/filters",
        json={
            "name": "Рідкісна категорія",
            # 4242 немає ні в снімку (SNAPSHOT_CATEGORY_IDS), ні в кеші.
            "params": {"category_id": 4242, "filter_enum_heating": ["diezel"]},
            "check_interval_seconds": 300,
        },
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert response.json()["params"]["filter_enum_heating"] == ["diezel"]
    assert response.json()["warnings"] == [], "перевірити не вдалося — тривожити нема про що"


async def test_stale_cache_is_good_enough_to_validate_against(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Протухлий довідник кращий за жодний: значення міняються рідше за день.

    Це та сама сходинка деградації, що й у `/dictionaries/*`, і тут вона
    працює на нашу користь: OLX лежить, а звірка все одно відбувається.
    """
    long_ago = (datetime.now(UTC) - timedelta(days=365)).isoformat()
    await redis.set(
        cache_key(f"category-filters:{HOUSES}"),
        json.dumps(
            {
                "fetched_at": long_ago,
                "items": [
                    {
                        "name": "filter_enum_heating",
                        "label": "Отопление",
                        "kind": "select",
                        "value_type": "string",
                        "values": [{"value": "centralized", "label": "Централизованное"}],
                    }
                ],
            }
        ),
    )
    use_olx(broken_olx())

    response = await client.post(
        "/filters", json=payload(filter_enum_heating=["diezel"]), headers=headers
    )

    assert response.status_code == 422


# ───────────── OLX прибрав значення після збереження → warnings ─────────────


async def test_value_removed_by_olx_becomes_a_warning_not_an_error(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Найделікатніший випадок задачі, і він настане неминуче.

    Фільтр збережений із валідним значенням; згодом OLX його прибрав.
    Відхилити при читанні означало б зламати робочий чужий фільтр — користувач
    його не міняв, змінився OLX. Тихо прийняти означало б лишити людину з
    порожньою видачею назавжди. Тому — прийняти й **зробити видимим**.
    """
    use_olx(working_olx())
    created = await client.post(
        "/filters", json=payload(filter_enum_heating=["solid_fuel"]), headers=headers
    )
    assert created.status_code == 201, created.text
    filter_id = created.json()["id"]
    assert created.json()["warnings"] == []

    # OLX прибрав «Твердотопливное»; кеш скидаємо, щоб побачити новий стан.
    await redis.delete(cache_key(f"category-filters:{HOUSES}"))
    use_olx(working_olx(heating=[{"value": "centralized", "label": "Централизованное"}]))

    response = await client.get(f"/filters/{filter_id}", headers=headers)

    assert response.status_code == 200, "читання чужого фільтра не має ставати помилкою"
    body = response.json()
    (warning,) = body["warnings"]
    assert warning["reason"] == "value_gone", "причина машиночитна — UI не парсить текст"
    assert warning["param"] == "filter_enum_heating"
    assert warning["value"] == "solid_fuel"
    assert "Опалення" in warning["message"], "фільтр названий українською"

    # Найважливіше: `params` недоторкані. Автоматично «полагодити» фільтр,
    # викинувши значення, означало б тихо його розширити.
    assert body["params"]["filter_enum_heating"] == ["solid_fuel"]
    assert body["is_active"] is True, "воркер продовжує працювати"


async def test_warning_names_the_gone_value_in_ukrainian(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Назву зниклого значення має віддати бекенд — більше нікому.

    У довіднику категорії його вже немає (саме тому попередження й існує), тож
    фронтенд знайти назву не може в принципі. Пам'ятає її словник перекладу
    (`app/olx/labels.py`), який живе окремо від відповіді OLX.
    """
    use_olx(working_olx())
    created = await client.post(
        "/filters", json=payload(filter_enum_heating=["solid_fuel"]), headers=headers
    )
    filter_id = created.json()["id"]

    await redis.delete(cache_key(f"category-filters:{HOUSES}"))
    use_olx(working_olx(heating=[{"value": "centralized", "label": "Централизованное"}]))

    (warning,) = (await client.get(f"/filters/{filter_id}", headers=headers)).json()["warnings"]

    assert warning["value_label"] == "Твердопаливне", "людина обирала назву, а не `solid_fuel`"
    assert warning["param_label"] == "Опалення"
    assert "Твердопаливне" in warning["message"]
    assert warning["value"] == "solid_fuel", "машиночитне значення лишається поруч із назвою"


async def test_warning_survives_in_the_list_and_on_toggle(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Позначку видно там, де користувач дивиться на фільтри, — у списку.

    І вмикання/вимикання через неї не блокується: `params` користувач не
    міняв, тож відбирати в нього робочу підписку за чужу зміну нема за що.
    """
    use_olx(working_olx())
    created = await client.post(
        "/filters", json=payload(filter_enum_heating=["heat_pump"]), headers=headers
    )
    filter_id = created.json()["id"]

    await redis.delete(cache_key(f"category-filters:{HOUSES}"))
    use_olx(working_olx(heating=HEATING_VALUES[:2]))  # «Тепловой насос» зник

    listed = await client.get("/filters", headers=headers)
    toggled = await client.patch(
        f"/filters/{filter_id}/active", json={"is_active": False}, headers=headers
    )

    assert [w["value"] for w in listed.json()[0]["warnings"]] == ["heat_pump"]
    assert toggled.status_code == 200
    assert [w["value"] for w in toggled.json()["warnings"]] == ["heat_pump"]


async def test_the_list_asks_the_dictionary_once_per_category(
    client: AsyncClient, headers: dict[str, str], use_olx: Callable[[httpx.MockTransport], Olx]
) -> None:
    """Двадцять фільтрів однієї категорії — не двадцять походів у Redis."""
    olx = use_olx(working_olx())
    for index in range(3):
        created = await client.post(
            "/filters",
            json={**payload(filter_enum_heating=["centralized"]), "name": f"Фільтр {index}"},
            headers=headers,
        )
        assert created.status_code == 201, created.text

    calls_before = olx.calls
    listed = await client.get("/filters", headers=headers)

    assert len(listed.json()) == 3
    assert olx.calls == calls_before, "довідник уже в кеші — в OLX ходити нема за чим"


# ───────── редагування фільтра з `warnings`: звіряється лише зміна ──────────
#
# Пастка, заради якої існує ця секція: `PUT` звіряв усі значення, що приїхали в
# запиті, тож фільтр із `value_gone` не можна було навіть перейменувати —
# форма надсилає `params` цілком, і незмінене значення поверталося 422 про
# поле, якого людина не чіпала. Гучна відмова без шляху вперед — та сама тиха
# відмова навпаки.


async def _filter_with_gone_value(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> int:
    """Збережений фільтр, значення якого OLX прибрав уже після збереження."""
    use_olx(working_olx())
    created = await client.post(
        "/filters", json=payload(filter_enum_heating=["solid_fuel"]), headers=headers
    )
    assert created.status_code == 201, created.text

    await redis.delete(cache_key(f"category-filters:{HOUSES}"))
    use_olx(working_olx(heating=[{"value": "centralized", "label": "Централизованное"}]))
    return int(created.json()["id"])


async def test_renaming_a_filter_with_a_gone_value_is_not_blocked(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Перейменування не має розбиватися об значення, яке прибрав OLX.

    Людина відкрила фільтр, змінила **лише назву** й натиснула «Зберегти».
    Форма надсилає `params` цілком — разом зі значенням, яке вона не чіпала.
    422 тут означав би помилку про поле, якого користувач не торкався, і без
    жодного шляху вперед: обійти його можна було б лише випадково здогадавшись
    прибрати умову.
    """
    filter_id = await _filter_with_gone_value(client, headers, redis, use_olx)

    response = await client.put(
        f"/filters/{filter_id}",
        json={**payload(filter_enum_heating=["solid_fuel"]), "name": "Нова назва"},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "Нова назва"
    # Друга половина умови, і не менш важлива за першу: пропустити звірку — не
    # те саме, що тихо «полагодити». Значення лишається рівно там, де було.
    assert body["params"]["filter_enum_heating"] == ["solid_fuel"]
    assert [w["reason"] for w in body["warnings"]] == ["value_gone"], "попередження лишається"


async def test_changing_the_interval_is_not_blocked_either(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Те саме для періодичності: це теж не вибір значення enum."""
    filter_id = await _filter_with_gone_value(client, headers, redis, use_olx)

    response = await client.put(
        f"/filters/{filter_id}",
        json={**payload(filter_enum_heating=["solid_fuel"]), "check_interval_seconds": 900},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["check_interval_seconds"] == 900
    assert response.json()["params"]["filter_enum_heating"] == ["solid_fuel"]


async def test_choosing_another_missing_value_is_still_rejected(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Пропуск стосується **незмінного** значення, а не редагування взагалі.

    Варто людині торкнутися того самого поля й обрати неіснуюче значення — 422
    повертається. Інакше «не блокувати перейменування» тихо перетворилося б на
    «більше ніколи не перевіряти `PUT`».
    """
    filter_id = await _filter_with_gone_value(client, headers, redis, use_olx)

    response = await client.put(
        f"/filters/{filter_id}", json=payload(filter_enum_heating=["diezel"]), headers=headers
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert _details(response)[0]["field"] == "params.filter_enum_heating"


async def test_removing_the_gone_condition_clears_the_warning(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """Шлях уперед: прибрати умову. Це робить людина, а не бекенд.

    Саме тому пропуск звірки безпечний — він нічого не вирішує за користувача.
    Тихо викинути значення на бекенді не можна: це розширило б чужу підписку
    (підписався на дизельні BMW — отримав усі).
    """
    filter_id = await _filter_with_gone_value(client, headers, redis, use_olx)

    response = await client.put(f"/filters/{filter_id}", json=payload(), headers=headers)

    assert response.status_code == 200, response.text
    assert "filter_enum_heating" not in response.json()["params"]
    assert response.json()["warnings"] == []


async def test_a_gone_value_moved_to_another_filter_is_still_checked(
    client: AsyncClient,
    headers: dict[str, str],
    redis: FakeRedis,
    use_olx: Callable[[httpx.MockTransport], Olx],
) -> None:
    """«Не змінилося» — це пара «фільтр + значення», а не саме значення.

    Те саме `solid_fuel`, підставлене в **інший** фільтр, — новий вибір, і
    звірка його ловить. Інакше одне застаріле значення відчиняло б двері всім
    іншим полям того самого фільтра.
    """
    filter_id = await _filter_with_gone_value(client, headers, redis, use_olx)

    response = await client.put(
        f"/filters/{filter_id}",
        json=payload(filter_enum_comfort=["solid_fuel"]),
        headers=headers,
    )

    assert response.status_code == 422
    assert _details(response)[0]["field"] == "params.filter_enum_comfort"
