"""Розбір сторінки пошуку AUTO.RIA — і насамперед відносного часу публікації.

Тести годуються **збереженими сторінками** (`fixtures/`), а не підробленими
об'єктами результату: інакше вони перевіряли б самі себе, а не розбір. Мережі
тут немає.

Головне рішення, яке тут стережеться: «N одиниць тому» читається як **старша**
межа (`now − (N + 1) одиниця`) — помилка в бік «молодше» дала б фальшиві
сповіщення, і збірка цього не помітила б.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.autoria import (
    MILEAGE_PARAM_KEY,
    YEAR_PARAM_KEY,
    AutoRiaParseError,
    parse_kyiv_datetime,
    parse_relative_time,
    parse_search,
)
from app.dedup.fetcher import render_photo_url
from app.olx import Offer

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)


def _by_id(offers: list[Offer], offer_id: int) -> Offer:
    return next(offer for offer in offers if offer.id == offer_id)


def _param(offer: Offer, key: str) -> object:
    return next(p["value"] for p in offer.raw.get("params", []) if p["key"] == key)


# ─────────────────────── відносний час: старша межа ───────────────────────


@pytest.mark.parametrize(
    ("text", "age"),
    [
        ("Хвилину тому", timedelta(minutes=2)),
        ("3 хвилини тому", timedelta(minutes=4)),
        ("25 хвилин тому", timedelta(minutes=26)),
        ("Годину тому", timedelta(hours=2)),
        ("21 годину тому", timedelta(hours=22)),
        ("6 годин тому", timedelta(hours=7)),
        ("День тому", timedelta(days=2)),
        ("2 дні тому", timedelta(days=3)),
        ("5 днів тому", timedelta(days=6)),
        ("21 день тому", timedelta(days=22)),
        ("Тиждень тому", timedelta(days=14)),
        ("2 тижні тому", timedelta(days=21)),
        ("Місяць тому", timedelta(days=60)),
        ("3 місяці тому", timedelta(days=120)),
        ("Рік тому", timedelta(days=730)),
        ("2 роки тому", timedelta(days=1095)),
        ("5 років тому", timedelta(days=2190)),
    ],
)
def test_relative_time_is_read_as_the_older_bound(text: str, age: timedelta) -> None:
    """🔴 «Годину тому» — вік від години до двох; беремо дві.

    Оголошення, прочитане старшим, ніж є, щонайбільше не дасть сповіщення;
    прочитане молодшим — дасть фальшиве. Обидва краї помилки однакової ширини,
    тож обирається безпечніший.
    """
    assert parse_relative_time(text, NOW) == NOW - age


def test_relative_time_is_case_and_space_insensitive() -> None:
    assert parse_relative_time("  2   ДНІ тому ", NOW) == NOW - timedelta(days=3)


def test_just_now_is_now() -> None:
    assert parse_relative_time("щойно", NOW) == NOW


def test_absolute_date_is_kyiv_midnight() -> None:
    # 12.11.2026 00:00 за Києвом — зимовий час, +02:00.
    assert parse_relative_time("12.11.2026", NOW) == datetime(2026, 11, 11, 22, 0, tzinfo=UTC)


@pytest.mark.parametrize("text", [None, "", "вчора", "колись", "тому", "12.13.2026"])
def test_unparsed_time_is_none_never_now(text: str | None) -> None:
    """Нерозібраний рядок — `None`: на ньому стоїть сторож `_undated_breakdown`.

    Підміна «зараз» вимкнула б сторожа й перетворила б злам на шквал «нових».
    """
    assert parse_relative_time(text, NOW) is None


def test_kyiv_datetime_still_parses_absolute_strings() -> None:
    assert parse_kyiv_datetime("2026-09-03 18:10:07") == datetime(2026, 9, 3, 15, 10, 7, tzinfo=UTC)
    assert parse_kyiv_datetime("не дата") is None


# ─────────────────────── сторінка пошуку ───────────────────────


def test_search_page_yields_every_card_once(feed_html: str) -> None:
    offers, total_pages = parse_search(feed_html, now=NOW)
    assert [offer.id for offer in offers] == [
        40507397,
        40445730,
        40685504,
        40789309,
        40666769,
        40753523,
    ]
    assert total_pages == 2


def test_order_of_the_page_is_preserved(feed_html: str) -> None:
    """Пошук іде з `order=7` (спершу нові) — порядок змістовний і не чіпається."""
    offers, _ = parse_search(feed_html, now=NOW)
    times = [offer.created_time for offer in offers]
    assert times == sorted(times, reverse=True)  # type: ignore[type-var]


def test_publication_time_comes_from_publish_time(feed_html: str) -> None:
    offers, _ = parse_search(feed_html, now=NOW)
    assert _by_id(offers, 40507397).created_time == NOW - timedelta(days=2)  # «День тому»
    assert _by_id(offers, 40753523).created_time == NOW - timedelta(days=15)  # «14 днів тому»


def test_refresh_time_is_unknown_not_invented(feed_html: str) -> None:
    """Окремого часу підняття в новому шаблоні немає — і ми його не вигадуємо."""
    offers, _ = parse_search(feed_html, now=NOW)
    assert all(offer.last_refresh_time is None for offer in offers)


def test_card_fields(feed_html: str) -> None:
    offers, _ = parse_search(feed_html, now=NOW)
    offer = _by_id(offers, 40445730)
    assert offer.url == "https://auto.ria.com/uk/auto_audi_a3_40445730.html"
    assert offer.title == "Audi A3 2019"
    assert offer.price is not None
    assert offer.price.value == Decimal(16999)
    assert offer.price.currency == "USD"
    assert offer.location.city_name == "Дніпро"
    assert offer.status == "active"
    assert offer.description


def test_year_and_mileage_land_in_params_in_olx_dialect(feed_html: str) -> None:
    offers, _ = parse_search(feed_html, now=NOW)
    offer = _by_id(offers, 40507397)
    assert _param(offer, YEAR_PARAM_KEY) == 2016  # з назви «Audi A3 2016»
    assert _param(offer, MILEAGE_PARAM_KEY) == 88  # «88 тис. км», у тисячах


def test_every_printed_currency_is_kept(feed_html: str) -> None:
    offers, _ = parse_search(feed_html, now=NOW)
    offer = _by_id(offers, 40789309)
    assert _param(offer, "price_USD") == 13900
    assert _param(offer, "price_UAH") == 630504


def test_photos_are_absolute_and_pass_through_render_unchanged(feed_html: str) -> None:
    offers, _ = parse_search(feed_html, now=NOW)
    for offer in offers:
        assert offer.photos, offer.id
        for photo in offer.photos:
            assert photo.link_template.startswith("https://cdn")
            assert (
                render_photo_url(photo.link_template, width=640, height=480) == photo.link_template
            )


def test_non_card_blocks_between_cards_are_skipped(feed_html: str) -> None:
    """Між картками стоять рекламні й службові шаблони — вони не оголошення."""
    assert "ColumnTemplate" in feed_html or "RowTemplate" in feed_html
    offers, _ = parse_search(feed_html, now=NOW)
    assert len(offers) == 6


# ─────────────────────── злам проти «нічого не знайдено» ───────────────────────


def test_empty_search_is_not_an_error(feed_empty: str) -> None:
    assert parse_search(feed_empty, now=NOW) == ([], 0)


def test_cards_without_publish_time_are_kept_undated(feed_without_dates: str) -> None:
    """Розмітка на місці, часу немає — злам ловить сторож проходу, не парсер."""
    offers, _ = parse_search(feed_without_dates, now=NOW)
    assert len(offers) == 6
    assert all(offer.created_time is None for offer in offers)


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>Доступ обмежено</body></html>",
        "<script>window.__PINIA__ = {не json</script>",
        '<script>window.__PINIA__ = {"page": {}};</script>',
    ],
)
def test_page_that_is_not_a_search_raises(html: str) -> None:
    with pytest.raises(AutoRiaParseError):
        parse_search(html, now=NOW)
