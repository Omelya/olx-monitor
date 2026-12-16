"""Відсів карток AUTO.RIA на нашому боці — `app/autoria/matching.py`.

Тести стоять на **збереженій живій сторінці пошуку** (`fixtures/search-audi-a3.html`),
а не на зліплених `Offer`: відсів має спрацювати на тому, що справді віддає
джерело. Мережі тут немає.

У фікстурі шість справжніх карток Audi A3 (між ними — службовий блок, його
відсіває парсер):

| id | рік | пробіг, тис. км | USD | UAH |
|---|---|---|---|---|
| 40507397 | 2016 | 88 | 16 500 | 748 440 |
| 40445730 | 2019 | 59 | 16 999 | 771 075 |
| 40685504 | 2017 | 77 | 16 499 | 748 395 |
| 40789309 | 2017 | 81 | 13 900 | 630 504 |
| 40666769 | 2024 | 36 | 15 000 | 680 400 |
| 40753523 | 2020 | 53 | 16 500 | 748 440 |

⚠️ **Цін у євро в живій видачі немає**, тож тести «різні валюти не
порівнюються числами» стоять на синтетичній картці (`_euro_offer`) — це єдина
зліплена картка з ціною, і вона так і названа.

🔴 **Головний тест файла — `test_olx_path_is_untouched`.** Відсів є властивістю
джерела AUTO.RIA, а не полінгу взагалі: OLX фільтрує на своєму боці, і другий
відсів над його видачею був би і зайвим, і небезпечним. Цей тест і є та межа.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.autoria import (
    CatalogEntry,
    CatalogIds,
    apply_filter,
    catalog_matches,
    matches,
    parse_search,
)
from app.models import Listing, ListingSource
from app.olx.models import Offer, OfferPrice
from app.schemas.filter import FilterParams
from app.services.polling import FilterPoller, PollStatus
from tests.autoria.conftest import html_response
from tests.test_polling import FakeOlx, make_filter, make_user, offer_payload, search_payload

#: id карток фікстури — щоб тести читались, а не розшифровувались.
Y2016 = 40507397
Y2019 = 40445730
Y2017A = 40685504
Y2017B = 40789309
Y2024 = 40666769
Y2020 = 40753523
ALL = {Y2016, Y2019, Y2017A, Y2017B, Y2024, Y2020}

#: Категорія «Легкові автомобілі» OLX. Потрібна тут лише тому, що `FilterParams`
#: вимагає хоч одного звужувального поля, а перевіряємо ми не її.
CARS = 108

AUDI_A3 = CatalogIds(
    brand=CatalogEntry(brand_id=6, brand_slug="audi"),
    models=(CatalogEntry(brand_id=6, brand_slug="audi", model_id=46, model_slug="a3"),),
)


def _ids(offers: list[Offer]) -> set[int]:
    return {offer.id for offer in offers}


def _feed(html: str) -> list[Offer]:
    return parse_search(html)[0]


def _euro_offer(amount: int = 57_000) -> Offer:
    """Синтетична картка з ціною лише в євро — у живій видачі такої немає."""
    return Offer(
        id=1,
        url="https://auto.ria.com/uk/auto_audi_a3_1.html",
        title="Audi A3 2018",
        price=OfferPrice(value=Decimal(amount), currency="EUR"),
        raw={"id": 1, "params": [{"key": "price_EUR", "value": amount}]},
    )


# ─────────────────────────── марка й модель ───────────────────────────


def test_cards_of_the_wanted_model_pass(feed_html: str) -> None:
    assert (
        _ids(apply_filter(_feed(feed_html), FilterParams(category_id=969), catalog=AUDI_A3)) == ALL
    )


def test_cards_of_another_brand_are_dropped(other_brand_html: str) -> None:
    """🔴 Саме та скарга: на фільтр «Audi A3» не має пройти BMW X1."""
    bmw = _feed(other_brand_html)
    assert bmw and all("bmw_x1" in offer.url for offer in bmw)
    assert apply_filter(bmw, FilterParams(category_id=969), catalog=AUDI_A3) == []


def test_another_model_of_the_same_brand_is_dropped(feed_html: str) -> None:
    audi_a4 = CatalogIds(
        brand=CatalogEntry(brand_id=6, brand_slug="audi"),
        models=(CatalogEntry(brand_id=6, brand_slug="audi", model_id=47, model_slug="a4"),),
    )
    assert apply_filter(_feed(feed_html), FilterParams(category_id=969), catalog=audi_a4) == []


def test_brand_without_model_accepts_any_model_of_it(feed_html: str) -> None:
    audi = CatalogIds(brand=CatalogEntry(brand_id=6, brand_slug="audi"))
    assert _ids(apply_filter(_feed(feed_html), FilterParams(category_id=969), catalog=audi)) == ALL


def test_hyphenated_slugs_match_either_spelling() -> None:
    """Як дефіс у slug-у потрапляє в посилання — не виміряно; приймаються обидва написання."""
    catalog = CatalogIds(
        brand=CatalogEntry(brand_id=48, brand_slug="mercedes-benz"),
        models=(
            CatalogEntry(brand_id=48, brand_slug="mercedes-benz", model_id=1, model_slug="c-class"),
        ),
    )
    for url in (
        "https://auto.ria.com/uk/auto_mercedes_benz_c_class_1.html",
        "https://auto.ria.com/uk/auto_mercedes-benz_c-class_1.html",
    ):
        assert catalog_matches(Offer(id=1, url=url, title="x"), catalog), url
    other = Offer(id=2, url="https://auto.ria.com/uk/auto_mercedes_benz_e_class_2.html", title="x")
    assert not catalog_matches(other, catalog)


def test_no_brand_means_no_brand_check(other_brand_html: str) -> None:
    offers = _feed(other_brand_html)
    assert (
        apply_filter(offers, FilterParams(category_id=CARS), catalog=CatalogIds(brand=None))
        == offers
    )


# ─────────────────────────── ціна ───────────────────────────


def test_price_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, price_from=14_000, price_to=16_500, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2016, Y2017A, Y2024, Y2020}


def test_price_bounds_are_inclusive(feed_html: str) -> None:
    """Межі включні — як і в OLX (`filter_float_price:from/:to`)."""
    params = FilterParams(category_id=CARS, price_from=16_500, price_to=16_500, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2016, Y2020}


def test_open_upper_bound_works(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, price_from=16_900, currency="USD")
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2019}


# ─────────────────── 🔴 валюта: числа різних валют не порівнюються ───────────────────


def test_different_currencies_are_never_compared_as_numbers() -> None:
    """🔴 57 000 EUR не є «в діапазоні 50 000–60 000 USD».

    Якби валюту не звіряли, картка потрапила б у діапазон **за числом**.
    """
    params = FilterParams(category_id=CARS, price_from=50_000, price_to=60_000, currency="USD")
    assert matches(_euro_offer(), params) is False


def test_matching_currency_lets_the_same_number_through() -> None:
    params = FilterParams(category_id=CARS, price_from=50_000, price_to=60_000, currency="EUR")
    assert matches(_euro_offer(), params) is True


def test_price_filter_without_currency_means_any_currency(feed_html: str) -> None:
    """🔴 Межа є, валюти немає — це «будь-яка валюта» (задача #1057)."""
    params = FilterParams(category_id=CARS, price_to=16_000)
    # Підходить, якщо сума вкладається хоч в одній із надрукованих валют: тут — у доларах.
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2017B, Y2024}


def test_price_in_a_currency_the_card_does_not_name_is_not_invented(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, price_to=10_000_000, currency="EUR")
    assert apply_filter(_feed(feed_html), params) == []


def test_hryvnia_filter_reads_the_hryvnia_price_printed_on_the_card(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, price_to=748_440, currency="UAH")
    assert _ids(apply_filter(_feed(feed_html), params)) == ALL - {Y2019}


# ─────────────────────────── рік ───────────────────────────


def test_year_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    params = FilterParams(
        category_id=CARS,
        **{"filter_float_motor_year:from": 2017, "filter_float_motor_year:to": 2019},
    )
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2019, Y2017A, Y2017B}


def test_year_from_alone_narrows(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": 2020})
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2024, Y2020}


def test_year_to_alone_narrows(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:to": 2016})
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2016}


def test_year_range_accepts_string_values(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": "2020"})
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2024, Y2020}


# ─────────────────────────── пробіг ───────────────────────────


def test_mileage_range_keeps_only_offers_inside_it(feed_html: str) -> None:
    params = FilterParams(category_id=CARS, **{"filter_float_motor_mileage_thou:to": 60})
    assert _ids(apply_filter(_feed(feed_html), params)) == {Y2019, Y2024, Y2020}


# ─────────────────────────── текстовий запит ───────────────────────────


def test_query_for_a_brand_absent_from_the_page_yields_nothing(feed_html: str) -> None:
    assert apply_filter(_feed(feed_html), FilterParams(query="skoda")) == []


def test_query_matches_brand_and_model_in_the_title(feed_html: str) -> None:
    assert _ids(apply_filter(_feed(feed_html), FilterParams(query="audi a3"))) == ALL


def test_query_is_case_insensitive(feed_html: str) -> None:
    assert _ids(apply_filter(_feed(feed_html), FilterParams(query="AUDI"))) == ALL


def test_query_words_are_conjunctive(feed_html: str) -> None:
    assert apply_filter(_feed(feed_html), FilterParams(query="audi x5")) == []


def test_query_matches_whole_tokens_only(feed_html: str) -> None:
    assert apply_filter(_feed(feed_html), FilterParams(query="aud")) == []


def test_query_is_not_matched_against_the_description(feed_html: str) -> None:
    """Шукаємо в назві, а не в описі — інакше чужа проза давала б збіги."""
    imported = next(offer for offer in _feed(feed_html) if offer.id == Y2024)
    assert "сша" in imported.description.lower()
    assert "сша" not in imported.title.lower()
    assert apply_filter(_feed(feed_html), FilterParams(query="сша")) == []


# ─────────── 🔴 напрямок помилки: немає ознаки → не збіг ───────────


def test_offer_without_the_attribute_is_dropped_not_kept() -> None:
    bare = Offer(id=1, url="https://auto.ria.com/uk/auto_audi_a3_1.html", title="Audi A3")
    params = FilterParams(category_id=CARS, **{"filter_float_motor_mileage_thou:to": 200})
    assert matches(bare, params) is False


def test_offer_without_price_is_dropped_when_filtering_by_price() -> None:
    priceless = Offer(id=1, url="https://auto.ria.com/x", title="Audi A3 2018")
    params = FilterParams(category_id=CARS, price_to=100_000, currency="USD")
    assert matches(priceless, params) is False


def test_price_without_currency_in_the_card_is_dropped() -> None:
    nameless = Offer(
        id=1,
        url="https://auto.ria.com/x",
        title="Audi A3 2018",
        price=OfferPrice(value=1000, currency=None),
    )
    params = FilterParams(category_id=CARS, price_to=100_000, currency="USD")
    assert matches(nameless, params) is False


def test_missing_attribute_is_irrelevant_when_not_filtering_by_it() -> None:
    bare = Offer(id=1, url="https://auto.ria.com/uk/auto_audi_a3_1.html", title="Audi A3 2024")
    params = FilterParams(category_id=CARS, **{"filter_float_motor_year:from": 2020})
    assert matches(bare, params) is False  # року в raw немає — фільтр за роком є
    assert matches(bare, FilterParams(category_id=CARS)) is True


# ─────────── порожній фільтр не має вирізати все підряд ───────────


def test_filter_without_comparable_conditions_keeps_everything(feed_html: str) -> None:
    offers = _feed(feed_html)
    assert len(offers) == 6
    assert apply_filter(offers, FilterParams(category_id=CARS)) == offers


def test_unmappable_conditions_do_not_narrow_anything(feed_html: str) -> None:
    offers = _feed(feed_html)
    params = FilterParams(category_id=CARS, region_id=25, city_id=268)
    assert apply_filter(offers, params) == offers


def test_order_is_preserved(feed_html: str) -> None:
    offers = _feed(feed_html)
    kept = apply_filter(offers, FilterParams(category_id=CARS, price_to=16_500, currency="USD"))
    assert [offer.id for offer in kept] == [o.id for o in offers if o.id != Y2019]


# ─────────────── клієнт: відсів справді ввімкнений у search() ───────────────


async def test_client_applies_the_filter_to_the_page(make_client: Any, feed_html: str) -> None:
    client, _ = make_client(html_response(200, feed_html))
    page = await client.search(FilterParams(query="skoda"))
    assert page.offers == ()


async def test_has_next_does_not_depend_on_the_filter(make_client: Any, feed_html: str) -> None:
    """«На наступній сторінці є картки» і «серед них є підхожі» — різні твердження."""
    client, _ = make_client(html_response(200, feed_html))
    page = await client.search(FilterParams(query="skoda"))
    assert page.offers == ()
    assert page.has_next is True


# ─────────────────── 🔴 шлях OLX лишився недоторканим ───────────────────


async def test_olx_path_is_untouched(db_session: AsyncSession) -> None:
    """🔴 Над видачею OLX другого відсіву немає — ті самі оголошення, що й були.

    Це **обов'язкова** властивість, а не побажання. OLX фільтрує на своєму
    боці й робить це краще за нас: він знає свою таксономію, свої категорійні
    фільтри і свої одиниці. Накласти зверху наш відсів означало б відрізати
    законну видачу — у відповіді OLX інші поля (ціна в `params[]`, гео-id
    замість назв міст, жодного `data-year`), і `matching.py` побачив би «ознаки
    немає» там, де вона є, і чесно викинув би все.

    Саме тому відсів живе в `AutoRiaClient.search`, а не у `FilterPoller`: межа
    проходить по джерелу, а не по полінгу.

    Фільтр тут узятий **найнезручніший з можливих**: авто-фільтр із роком,
    пробігом і ціною в USD — тобто рівно той набір умов, який відсів уміє
    застосувати, — а оголошення OLX жодної з цих ознак у своєму `raw` не
    несуть. Якби відсів колись переїхав у `FilterPoller`, цей прохід повернув
    би нуль, і тест упав би.
    """
    user = await make_user(db_session, "olx-untouched@example.com")
    instance = await make_filter(
        db_session,
        user,
        params={
            "query": "passat b7",
            "category_id": CARS,
            "price_from": 1_000,
            "price_to": 9_000,
            "currency": "USD",
            "filter_float_motor_year:from": 2010,
            "filter_float_motor_mileage_thou:to": 200,
        },
    )
    olx = FakeOlx(search_payload([offer_payload(1001), offer_payload(1002)]))

    result = await FilterPoller(db_session, olx).poll(instance.id)

    assert result.status is PollStatus.OK
    # Прийшли всі — відсіву над OLX немає.
    assert result.offers == 2
    assert sorted(await db_session.scalars(select(Listing.olx_id))) == [1001, 1002]
    # І все, що лягло, лягло саме як OLX: другого джерела цей прохід не чіпав.
    assert set(await db_session.scalars(select(Listing.source))) == {ListingSource.OLX}


async def test_olx_request_params_are_unchanged(db_session: AsyncSession) -> None:
    """Те саме з іншого боку: у OLX питаємо рівно те, що питали й раніше.

    Попередній тест дивиться на відповідь, цей — на **запит**. Разом вони
    закривають обидва способи зачепити чужий шлях: відрізати видачу після
    відповіді й зіпсувати умови до неї.
    """
    user = await make_user(db_session, "olx-params@example.com")
    params = {"query": "passat b7", "category_id": CARS, "price_to": 9_000}
    instance = await make_filter(db_session, user, params=params)
    olx = FakeOlx(search_payload([offer_payload(1001)]))

    await FilterPoller(db_session, olx).poll(instance.id)

    assert olx.calls == 1
    asked = olx.searches[0]
    assert asked.query == "passat b7"
    assert asked.category_id == CARS
    assert asked.price_to == 9_000
