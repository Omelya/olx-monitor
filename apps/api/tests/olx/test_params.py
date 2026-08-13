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
