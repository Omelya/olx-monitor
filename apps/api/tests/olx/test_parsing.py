"""Розбір відповіді OLX — проти справжніх зразків із розвідки.

Кожен тест тут відповідає одній пастці, задокументованій у
`docs/olx-api/README.md`: ціна всередині `params[]`, промо понад `limit`,
`link` як шаблон, `<br />` в описі, «немає ціни» як валідний випадок.
"""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest

from app.olx import RAW_KEPT_KEYS, Offer, OlxParseError, SearchPage, strip_html

# ──────────────────────────────── ціна ────────────────────────────────


def test_price_is_extracted_from_params_array(single_offer: dict[str, Any]) -> None:
    """Ціни як окремого поля не існує — вона лежить у `params[key="price"]` (§8.2)."""
    offer = Offer.from_api(single_offer)

    assert offer.price is not None
    assert offer.price.value == Decimal("4500")
    assert offer.price.currency == "UAH"
    assert offer.price.negotiable is True


def test_previous_price_is_kept(single_offer: dict[str, Any]) -> None:
    """`previous_value` — безкоштовне відстеження зниження ціни для хвилі 3."""
    offer = Offer.from_api(single_offer)

    assert offer.price is not None
    assert offer.price.previous_value == Decimal("4800")
    assert offer.price.is_reduced is True


def test_price_without_previous_value(filtered_response: dict[str, Any]) -> None:
    """Звичайний випадок: ціну не міняли — `previous_value` порожній."""
    offer = Offer.from_api(filtered_response["data"][0])

    assert offer.price is not None
    assert offer.price.value == Decimal("6500")
    assert offer.price.previous_value is None
    assert offer.price.is_reduced is False


def test_offer_without_price_is_valid(single_offer: dict[str, Any]) -> None:
    """Оголошення без ціни — це вакансія, а не збій розбору (§8.2).

    Зразка вакансії розвідка не зберегла, тому беремо справжнє оголошення й
    прибираємо з `params[]` саме той елемент, якого в вакансії немає.
    """
    payload = copy.deepcopy(single_offer)
    payload["params"] = [param for param in payload["params"] if param["key"] != "price"]

    offer = Offer.from_api(payload)

    assert offer.price is None
    assert offer.title  # решта полів розібралася як звичайно
    assert offer.state == "used"


def test_state_comes_from_the_same_params_array(single_offer: dict[str, Any]) -> None:
    """`new`/`used` лежить там само, де ціна, — у `params[]` (§8.2)."""
    assert Offer.from_api(single_offer).state == "used"


# ──────────────────────────────── фото ────────────────────────────────


def test_photo_link_is_a_template_with_substitution(single_offer: dict[str, Any]) -> None:
    """`link` містить `{width}`/`{height}` — зберігаємо шаблон, підставляємо на місці (§8.4)."""
    photo = Offer.from_api(single_offer).photos[0]

    assert "{width}" in photo.link_template
    assert photo.url(800, 600).endswith("/image;s=800x600")
    assert photo.url().endswith("/image;s=1000x1000")
    # Розміри в об'єкті — це оригінал, а не те, що поверне url().
    assert (photo.width, photo.height) == (1024, 768)


def test_all_photos_are_parsed(single_offer: dict[str, Any]) -> None:
    assert len(Offer.from_api(single_offer).photos) == 3


# ──────────────────────────────── опис ────────────────────────────────


def test_description_keeps_html_and_adds_clean_text(single_offer: dict[str, Any]) -> None:
    """Сирий HTML зберігаємо, очищений текст — окремо (§8.1)."""
    offer = Offer.from_api(single_offer)

    assert "<br />" in offer.description_html
    assert "<br" not in offer.description
    assert offer.description.startswith("Смартфон Google Pixel 7\nТелефон вживаний")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Головний випадок: OLX віддає тег і справжній перевід рядка разом —
        # порожнього рядка між рядками бути не має.
        ("Перший<br />\nДругий", "Перший\nДругий"),
        ("Перший<br/>Другий", "Перший\nДругий"),
        ("Перший<BR />Другий", "Перший\nДругий"),
        # Подвійний <br /> — це вже абзац, його лишаємо.
        ("Абзац<br />\n<br />\nНовий", "Абзац\n\nНовий"),
        ("<p>Абзац</p><p>Другий</p>", "Абзац\n\nДругий"),
        ("<b>жирний</b> текст", "жирний текст"),
        ("5&nbsp;000 грн &amp; торг", "5 000 грн & торг"),
        ("&lt;b&gt;не тег&lt;/b&gt;", "<b>не тег</b>"),
        # Одинокий «<» у тексті тегом не вважається.
        ("ціна < 5000", "ціна < 5000"),
        ("  зайві   пробіли  ", "зайві пробіли"),
        ("", ""),
        (None, ""),
    ],
)
def test_strip_html(raw: str | None, expected: str) -> None:
    assert strip_html(raw) == expected


# ─────────────────────────── решта полів ────────────────────────────


def test_documented_fields_are_all_parsed(single_offer: dict[str, Any]) -> None:
    """Перелік з ТЗ: id, url, час, статус, business, категорія, локація, координати."""
    offer = Offer.from_api(single_offer)

    assert offer.id == 930202706
    assert offer.url.startswith("https://www.olx.ua/d/uk/obyavlenie/")
    assert offer.title == "Google pixel 7 8/256"
    assert offer.status == "active"
    assert offer.business is False
    assert offer.category_id == 85
    assert offer.category_type == "electronics"

    assert offer.created_time is not None
    assert offer.created_time.isoformat() == "2026-07-28T13:11:38+03:00"
    assert offer.last_refresh_time is not None
    assert offer.valid_to_time is not None
    # Підняте оголошення: створене два тижні тому, «найновіше» — сьогодні (§6.1).
    assert offer.was_bumped is True

    assert offer.location.city_id == 268
    assert offer.location.city_name == "Київ"
    assert offer.location.region_id == 25
    assert offer.location.district_name == "Солом'янський"
    assert offer.location.as_text == "Київська область, Київ, Солом'янський"
    assert (offer.latitude, offer.longitude) == (50.41313, 30.44339)


def test_partner_code_is_kept(single_offer: dict[str, Any]) -> None:
    """`partner.code` — ознака імпорту; саме там ламається `refresh >= created` (§6.3).

    У збережених зразках усі оголошення власні (`partner: null`), тому
    партнерське відтворюємо тим самим кодом, який бачила розвідка.
    """
    assert Offer.from_api(single_offer).partner_code is None

    imported = copy.deepcopy(single_offer)
    imported["partner"] = {"code": "otomoto_pl_form"}

    assert Offer.from_api(imported).partner_code == "otomoto_pl_form"


def test_raw_payload_is_cut_down_to_the_allowlist(single_offer: dict[str, Any]) -> None:
    """`raw` більше не «повна відповідь»: зайве відсівається просто тут.

    Раніше цей тест перевіряв протилежне — що вціліли `safedeal` і `user`. Разом
    з ними в `listings.raw` осідали ім'я та `uuid` продавця, яких ніхто не читає
    (§12.1, місія М1). Повний сторож — у `tests/test_listing_raw.py`; тут лише
    видно, на якому кроці це відбувається.
    """
    offer = Offer.from_api(single_offer)

    assert set(offer.raw) == RAW_KEPT_KEYS
    assert "user" not in offer.raw and "safedeal" not in offer.raw


def test_payload_without_id_is_a_parse_error() -> None:
    """Схема поїхала — має бути гучно, а не `None` десь глибше по коду."""
    with pytest.raises(OlxParseError):
        Offer.from_api({"title": "без id", "url": "https://olx.ua/x"})


def test_unexpected_extra_fields_do_not_break_parsing(single_offer: dict[str, Any]) -> None:
    """API неофіційне: нові поля з'являтимуться, і це не привід падати."""
    payload = copy.deepcopy(single_offer)
    payload["totally_new_field"] = {"whatever": True}

    assert Offer.from_api(payload).id == 930202706


# ─────────────────────────── сторінка видачі ────────────────────────────


def test_promoted_offers_are_split_off_by_index() -> None:
    """`metadata.promoted` — це **індекси** в `data[]`, а не id (§3.4)."""
    data = [_offer_stub(index) for index in range(6)]
    payload = {"data": data, "metadata": {"promoted": [0, 1, 4]}, "links": {}}

    page = SearchPage.from_api(payload, limit=3, offset=0)

    assert [offer.id for offer in page.offers] == [2, 3, 5]
    assert [offer.id for offer in page.promoted] == [0, 1, 4]
    assert page.promoted_indexes == (0, 1, 4)


def test_promoted_indexes_beyond_data_are_ignored(search_response: dict[str, Any]) -> None:
    """Зразок обрізаний до 3 оголошень, а `promoted` лишилася від повної відповіді.

    Індекси 13, 14, 15, 26… просто не мають відповідників — вилетіти на
    `IndexError` тут було б найдурнішим способом зламати fetcher.
    """
    assert search_response["metadata"]["promoted"] == [0, 1, 2, 13, 14, 15, 26, 27, 28]

    page = SearchPage.from_api(search_response, limit=25, offset=0)

    assert page.promoted_indexes == (0, 1, 2)
    assert len(page.promoted) == 3
    assert page.offers == ()


def test_page_metadata_is_parsed(search_response: dict[str, Any]) -> None:
    """`total_elements` — це стеля пагінації, а не кількість збігів (§3.3)."""
    page = SearchPage.from_api(search_response, limit=25, offset=0)

    assert page.total_elements == 1000
    assert page.visible_total_count == 75796
    assert page.has_next is True
    assert (page.limit, page.offset) == (25, 0)


def test_page_without_next_link_is_the_last_one(search_response: dict[str, Any]) -> None:
    payload = copy.deepcopy(search_response)
    payload["links"].pop("next")

    assert SearchPage.from_api(payload, limit=25, offset=1000).has_next is False


def test_oldest_offer_helps_decide_whether_to_read_further(
    search_response: dict[str, Any],
) -> None:
    """Точка входу для §6.4: «найстаріший на сторінці» рахується по органіці."""
    payload = copy.deepcopy(search_response)
    payload["metadata"]["promoted"] = []

    page = SearchPage.from_api(payload, limit=25, offset=0)
    oldest = page.oldest_offer
    created = [offer.created_time for offer in page.offers if offer.created_time is not None]

    assert oldest is not None
    assert oldest.created_time == min(created)


def test_response_without_data_is_a_parse_error() -> None:
    with pytest.raises(OlxParseError):
        SearchPage.from_api({"metadata": {}}, limit=50, offset=0)


def _offer_stub(offer_id: int) -> dict[str, Any]:
    """Мінімальне оголошення — для тестів, де важлива лише позиція в `data[]`."""
    return {"id": offer_id, "url": f"https://www.olx.ua/d/{offer_id}", "title": f"Лот {offer_id}"}
