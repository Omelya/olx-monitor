"""Мапінг `FilterParams` → query-параметри OLX.

Чому ці тести перевіряють **зібраний набір параметрів**, а не те, що запит
пройшов: OLX мовчки ігнорує невідомі параметри (`docs/olx-api/README.md`,
§3.2). Друкарська помилка в імені не дасть ні 400, ні попередження — фільтр
просто працюватиме ширше, ніж просив користувач, і жоден «запит повернув 200»
цього не помітить.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.olx import build_search_params
from app.schemas.filter import Currency, FilterParams, ItemState, OwnerType, SortBy


def test_every_filter_field_maps_to_its_olx_name() -> None:
    """Повний набір полів — і жодного «майже правильного» імені."""
    params = FilterParams(
        query="iphone 15",
        category_id=85,
        region_id=25,
        city_id=268,
        district_id=17,
        distance=30,
        price_from=5000,
        price_to=20000,
        currency=Currency.UAH,
        state=[ItemState.USED],
        owner_type=OwnerType.PRIVATE,
        sort_by=SortBy.CREATED_AT_DESC,
    )

    assert build_search_params(params) == {
        "query": "iphone 15",
        "category_id": "85",
        "region_id": "25",
        "city_id": "268",
        "district_id": "17",
        "distance": "30",
        "filter_float_price:from": "5000",
        "filter_float_price:to": "20000",
        "currency": "UAH",
        "filter_enum_state[0]": "used",
        "owner_type": "private",
        "sort_by": "created_at:desc",
    }


def test_unset_fields_do_not_appear() -> None:
    """`None` — це «не фільтрувати», а не «фільтрувати порожнім»."""
    assert build_search_params(FilterParams(query="iphone")) == {"query": "iphone"}


def test_state_list_is_indexed() -> None:
    """`filter_enum_state[0]`, `[1]` — індекс обов'язковий (§3.1).

    Без нього (`filter_enum_state=new`) OLX параметр мовчки проігнорує.
    """
    params = FilterParams(query="iphone", state=[ItemState.NEW, ItemState.USED])

    assert build_search_params(params) == {
        "query": "iphone",
        "filter_enum_state[0]": "new",
        "filter_enum_state[1]": "used",
    }


def test_distance_goes_as_is_in_kilometres() -> None:
    """`distance` зветься так само в нас і в OLX — окремого мапінгу немає (§3.6.1).

    Ім'я тут не дрібниця: веб OLX пише радіус в адресі як `search[dist]=30`, і
    саме `dist`/`radius`/`search[dist]` розвідка перевірила — усі чотири дали
    200 і **не змінили вибірки** (§3.2). Помилитися можна тихо, тож звіряємо
    зібраний набір.
    """
    params = FilterParams(city_id=268, distance=30)

    assert build_search_params(params) == {"city_id": "268", "distance": "30"}


def test_zero_distance_is_not_sent() -> None:
    """`distance=0` ≡ відсутність параметра (§3.6.2) — ключ не кладемо взагалі.

    Та сама доктрина, що для `filter_bool_*`: «без фільтра» — це відсутність
    ключа, а не нуль у ньому.
    """
    assert build_search_params(FilterParams(city_id=268, distance=0)) == {"city_id": "268"}


def test_empty_state_list_means_no_restriction() -> None:
    assert build_search_params(FilterParams(query="iphone", state=[])) == {"query": "iphone"}


def test_price_uses_olx_names_and_no_trailing_zero() -> None:
    """`price_from` у нас `float`, але в URL має поїхати `5000`, а не `5000.0`."""
    params = FilterParams(query="iphone", price_from=5000, price_to=20000.5)

    query = build_search_params(params)

    assert query["filter_float_price:from"] == "5000"
    assert query["filter_float_price:to"] == "20000.5"


def test_extra_category_filters_pass_through_as_is() -> None:
    """Категорійні фільтри (`return_filters=true`, §4.2) прокидаються без перекладу."""
    params = FilterParams.model_validate(
        {
            "category_id": 85,
            "filter_enum_operating_system": ["1", "2"],
            "filter_float_screen_size:from": 6,
        }
    )

    assert build_search_params(params) == {
        "category_id": "85",
        "filter_enum_operating_system[0]": "1",
        "filter_enum_operating_system[1]": "2",
        "filter_float_screen_size:from": "6",
    }


def test_explicit_field_wins_over_duplicate_extra_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`state` і `filter_enum_state` разом — колізія, про яку має бути видно в логах."""
    params = FilterParams.model_validate(
        {"category_id": 85, "state": ["used"], "filter_enum_state": ["new"]}
    )

    with caplog.at_level("WARNING"):
        query = build_search_params(params)

    assert query["filter_enum_state[0]"] == "used"
    assert "filter_enum_state[0]" in caplog.text


def test_bool_filter_formats_as_one_zero_not_true_false() -> None:
    """OLX чекає `filter_bool_x=1`/`=0`, а не `true`/`false` (§4.3.2, §4.3.3)."""
    params = FilterParams.model_validate({"category_id": 6, "filter_bool_eoselia": True})

    assert build_search_params(params) == {
        "category_id": "6",
        "filter_bool_eoselia": "1",
    }


def test_bool_filter_false_is_explicit_no_not_absence() -> None:
    """`=0` — явне «ні»: кат. 6 `=1` → 6839, `=0` → 25300 з бази 61913 (§4.3.3)."""
    params = FilterParams.model_validate({"category_id": 6, "filter_bool_eoselia": False})

    assert build_search_params(params) == {
        "category_id": "6",
        "filter_bool_eoselia": "0",
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"filter_enum_fuel_type": ["543"]},
        {"filter_enum_fuel_type[0]": "543"},
        {"filter_float_total_area:from": 200},
        {"filter_float_total_area:to": 60},
        {"filter_bool_eoselia": True},
        {"filter_bool_eoselia": False},
    ],
    ids=[
        "enum список",
        "enum вже індексований",
        "float :from",
        "float :to",
        "bool true",
        "bool false",
    ],
)
def test_round_trip_build_then_validate(extra: dict[str, object]) -> None:
    """Те, що згенерував `build_search_params`, `FilterParams` мусить приймати без помилок.

    Це закриває конкретний баг розвідки #462/#463: `_indexed` у цьому модулі
    генерував ключі на кшталт `filter_enum_fuel_type[0]`, а стара регулярка
    в `FilterParams` таку форму відхиляла.
    """
    source = FilterParams.model_validate({"category_id": 108, **extra})
    built = build_search_params(source)

    # Ключі вже в "сирій" OLX-формі (з `:` і `[]`) — саме такий словник
    # і мав би прийняти FilterParams як `model_extra`.
    round_tripped = FilterParams.model_validate(built)

    assert round_tripped.category_id == 108


def test_distance_uses_the_only_name_that_changed_the_result_set(
    distance_probes: dict[str, Any],
) -> None:
    """Ім'я радіуса звіряється зі зразком розвідки, а не з нашою пам'яттю.

    Розвідка перевірила п'ять кандидатів (`distance`, `dist`, `radius`,
    `search[dist]`, `d`) — усі п'ять дали 200, і рівно один змінив
    `visible_total_count` (§3.6.1). Тобто одруківка тут не впаде тестом на
    «запит пройшов»: єдиний надійний еталон — той самий зразок.
    """
    probes = distance_probes["candidate_names"]
    working = {name for name, probe in probes.items() if probe["changes_the_result_set"]}
    assert working == {"distance"}, "зразок розвідки змінився — перечитай §3.6.1"

    built = build_search_params(FilterParams(city_id=268, distance=30))

    assert working <= built.keys()
    # Решта кандидатів — тиха пастка §3.2: 200 і жодного впливу на вибірку.
    assert not (probes.keys() - working) & built.keys()


def test_paging_and_return_filters_are_optional() -> None:
    """Мапінг фільтра можна перевірити окремо від пагінації — і навпаки."""
    params = FilterParams(query="iphone")

    assert build_search_params(params, limit=50, offset=100, return_filters=True) == {
        "query": "iphone",
        "limit": "50",
        "offset": "100",
        "return_filters": "true",
    }


def test_built_query_matches_recorded_olx_url(filtered_response: dict[str, Any]) -> None:
    """Еталон — URL, який OLX сам повернув у `links.next` під час розвідки.

    Найсильніший тест мапінгу: порівнюємо не з нашим уявленням про імена
    параметрів, а з тим, що реально пішло в OLX і дало очікувану видачу
    (зразок `offers-search-combined-filters.json` — 8 фільтрів одночасно).
    """
    recorded = httpx.URL(filtered_response["links"]["next"]["href"])
    # У `next` зсув уже наступної сторінки — беремо його ж, щоб порівнювати
    # словники цілком, без винятків для окремих ключів.
    expected = dict(recorded.params)

    params = FilterParams(
        category_id=85,
        region_id=25,
        city_id=268,
        price_from=2000,
        price_to=12000,
        state=[ItemState.USED],
        owner_type=OwnerType.PRIVATE,
        sort_by=SortBy.CREATED_AT_DESC,
        currency=Currency.UAH,
    )
    built = build_search_params(params, limit=3, offset=3)

    assert built == expected
