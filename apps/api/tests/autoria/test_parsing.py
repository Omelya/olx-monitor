"""Розбір стрічки AUTO.RIA — і насамперед час публікації.

Тести годуються **збереженим HTML** (`fixtures/`), а не підробленими об'єктами
результату: інакше вони перевіряли б самі себе, а не парсинг. Мережі тут немає.

Головний тест файла — `test_published_at_comes_from_add_date`. Він захищає
рішення, помилка в якому не ламає збірку: вимір #774 знайшов 72 % карток,
піднятих після публікації, тож `data-update-date` замість `data-add-date`
перетворив би продукт на розсилку фальшивих «новинок».
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.autoria import (
    MILEAGE_PARAM_KEY,
    YEAR_PARAM_KEY,
    AutoRiaParseError,
    parse_feed,
    parse_kyiv_datetime,
)
from app.dedup.fetcher import render_photo_url
from app.olx import Offer
from app.olx.models import VIN_PARAM_KEY, parse_vin, raw_vin

# ─────────────────────── головне: add ≠ update ───────────────────────


def test_published_at_comes_from_add_date(feed_html: str) -> None:
    """🔴 `data-add-date` → `published_at`, і саме він, а не `data-update-date`.

    У фікстурі є картка, яку додали 13.08 і підняли 05.09 — 23 дні різниці.
    Якби мапінг переплутали, це оголошення прилетіло б користувачу як «щойно
    з'явилось». Саме цей випадок вимір #774 знайшов у 71 картки з 99.
    """
    offers, _ = parse_feed(feed_html)
    bumped = _by_id(offers, 39879481)

    # Київський час у фікстурі: додано 2026-08-13 19:46:08, піднято
    # 2026-09-05 16:46:03. Обидва — літні, тобто +03:00.
    assert bumped.created_time == datetime(2026, 8, 13, 16, 46, 8, tzinfo=UTC)
    assert bumped.last_refresh_time == datetime(2026, 9, 5, 13, 46, 3, tzinfo=UTC)
    # Те саме твердження з іншого боку: різниця величезна й лежить у той бік.
    assert bumped.last_refresh_time > bumped.created_time
    assert (bumped.last_refresh_time - bumped.created_time).days == 22


def test_bumped_offer_is_recognised_as_bumped(feed_html: str) -> None:
    """`was_bumped` спрацьовує на AUTO.RIA так само, як на OLX.

    Це не окреме знання про друге джерело, а перевірка того, що дати лягли в
    ті самі поля: властивість рахує різницю `refresh - created`.
    """
    offers, _ = parse_feed(feed_html)
    assert _by_id(offers, 39879481).was_bumped is True
    assert _by_id(offers, 40213930).was_bumped is False


def test_offer_without_bump_has_equal_dates(feed_html: str) -> None:
    """Картка, яку не піднімали, дає однакові `add` і `update` — обидва проставлені."""
    offer = _by_id(parse_feed(feed_html)[0], 40213930)
    assert offer.created_time == datetime(2026, 8, 17, 13, 4, 18, tzinfo=UTC)
    assert offer.created_time == offer.last_refresh_time


# ─────────────────────────── часовий пояс ───────────────────────────
#
# Зсуву в рядку немає — це київський місцевий час, і пояс проставляємо самі
# (§2.5.2, крок 5: «місце для помилки на годину двічі на рік»).


def test_summer_time_is_three_hours_ahead() -> None:
    """Літо: Київ = UTC+3."""
    assert parse_kyiv_datetime("2026-07-15 12:00:00") == datetime(2026, 7, 15, 9, 0, tzinfo=UTC)


def test_winter_time_is_two_hours_ahead() -> None:
    """Зима: Київ = UTC+2."""
    assert parse_kyiv_datetime("2026-01-15 12:00:00") == datetime(2026, 1, 15, 10, 0, tzinfo=UTC)


def test_march_transition_skips_an_hour() -> None:
    """Березневий перехід: 29.03.2026 о 03:00 стрілку переводять уперед.

    До переходу зсув +2, після — +3. Дві мітки з різницею в годину місцевого
    часу мають дати різницю **дві** години в UTC — саме так і губиться година
    в наївного парсера.
    """
    before = parse_kyiv_datetime("2026-03-29 02:59:59")
    after = parse_kyiv_datetime("2026-03-29 04:00:00")
    assert before == datetime(2026, 3, 29, 0, 59, 59, tzinfo=UTC)
    assert after == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
    assert (after - before).total_seconds() == 1


def test_october_transition_repeats_an_hour() -> None:
    """Жовтневий перехід: 25.10.2026 о 04:00 стрілку переводять назад.

    Година 03:00–03:59 трапляється двічі, і рядок `2026-10-25 03:30:00` сам по
    собі неоднозначний. Читаємо його як `fold=0` — літній час, тобто **ранішу**
    з двох UTC-міток: із двох прочитань свіжішого не буває, і помилитися в бік
    «оголошення старше» безпечніше, ніж навпаки (та сама доктрина, що в
    `_is_fresh`).
    """
    ambiguous = parse_kyiv_datetime("2026-10-25 03:30:00")
    assert ambiguous == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)

    # Однозначні сусіди по обидва боки — щоб було видно, що зсув справді поїхав.
    assert parse_kyiv_datetime("2026-10-25 02:30:00") == datetime(2026, 10, 24, 23, 30, tzinfo=UTC)
    assert parse_kyiv_datetime("2026-10-25 05:30:00") == datetime(2026, 10, 25, 3, 30, tzinfo=UTC)


def test_parsed_dates_are_always_utc(feed_html: str) -> None:
    """У БД лягає UTC, як і для OLX, — і жодної наївної дати назовні."""
    offers, _ = parse_feed(feed_html)
    for offer in offers:
        for moment in (offer.created_time, offer.last_refresh_time):
            assert moment is not None
            assert moment.tzinfo is not None
            assert moment.utcoffset() == datetime(2026, 1, 1, tzinfo=UTC).utcoffset()


@pytest.mark.parametrize("value", ["", None, "вчора", "2026-13-45 99:99:99", "2026-09-03"])
def test_unparsable_date_becomes_none(value: str | None) -> None:
    """🔴 Дату, яку не розібрали, ми **не вигадуємо**.

    `datetime.now()` тут перетворив би тиху сліпоту на шквал фальшивих
    сповіщень: усе, чого ми не зрозуміли, виглядало б щойно опублікованим.
    `None` — єдина чесна відповідь, і саме її чекають `_is_fresh`
    і `_undated_breakdown`.
    """
    assert parse_kyiv_datetime(value) is None


# ─────────────────────────── редизайн і порожнеча ───────────────────────────


def test_feed_without_date_attributes_still_parses(feed_without_dates: str) -> None:
    """Розмітка є, атрибутів дати немає — оголошення розбираються, дати `None`.

    Це не помилка розбору: джерело відповіло, картки на місці. Вердикт «джерелу
    більше не можна вірити» ухвалює прохід (`_undated_breakdown`), і саме тому
    парсер тут не падає — інакше сторож не побачив би нічого, крім винятку.
    """
    offers, _ = parse_feed(feed_without_dates)
    assert len(offers) == 3
    assert all(offer.created_time is None for offer in offers)
    assert all(offer.last_refresh_time is None for offer in offers)
    # Решта полів при цьому ціла — зникли рівно дати.
    assert all(offer.title for offer in offers)


def test_empty_feed_is_not_an_error(feed_empty: str) -> None:
    """«Нічого не знайдено» — нормальна робоча ситуація, а не злам.

    Порожня стрічка й стрічка без дат — два різні стани, і плутати їх не можна
    (§2.5.2, крок 7). Тут перевіряється перший бік цієї межі, наскрізний — у
    `tests/autoria/test_polling_integration.py`.
    """
    offers, has_next = parse_feed(feed_empty)
    assert offers == []
    assert has_next is False


def test_not_a_feed_raises(feed_html: str) -> None:
    """Чужа сторінка (капча, помилка, редирект) — це вже `AutoRiaParseError`."""
    with pytest.raises(AutoRiaParseError, match="не схожа на стрічку"):
        parse_feed("<html><body><h1>Access denied</h1></body></html>")


# ─────────────────────────── пастка шаблону ───────────────────────────


def test_placeholder_template_is_not_an_offer(feed_html: str) -> None:
    """⚠️ Секція-шаблон із `data-advertisement-id="{id}"` — не оголошення.

    Вона є на **кожній** сторінці стрічки й дати не має ніколи. Парсер, який
    віддавав би її, приносив би одну картку без часу публікації щопроходу —
    тобто рівно той сигнал, який шукає `_undated_breakdown`, тільки завжди й
    даремно. У фікстурі секцій `ticket-item` чотири, оголошень має бути три.
    """
    assert feed_html.count('<section class="ticket-item ') == 4
    offers, _ = parse_feed(feed_html)
    assert len(offers) == 3
    assert {offer.id for offer in offers} == {39879481, 40213930, 2075973}


def test_promoted_new_car_slot_is_a_normal_offer(feed_html: str) -> None:
    """Промо-слот нового авто (`NewAuto`) дату **має** — тож іде в органіку.

    На відміну від промо в OLX, тут це звичайне оголошення з боку відсічки
    свіжості, і викидати його означало б викидати справжні дані.
    """
    promoted = _by_id(parse_feed(feed_html)[0], 2075973)
    assert promoted.created_time == datetime(2026, 9, 3, 10, 5, 51, tzinfo=UTC)
    assert "newauto" in promoted.url


# ─────────────────────────── решта полів картки ───────────────────────────


def test_offer_fields_are_taken_from_the_card(feed_html: str) -> None:
    """Те, що є в картці, розкладається; чого немає — лишається порожнім."""
    offer = _by_id(parse_feed(feed_html)[0], 40213930)
    assert offer.url == "https://auto.ria.com/uk/auto_jcb_531_70_40213930.html"
    assert offer.title == "JCB 531-70 2020 в Києві"
    assert offer.price is not None
    assert offer.price.currency == "EUR"
    assert offer.price.value == 57000
    assert offer.location.city_name == "Київ"
    assert offer.status == "active"


def test_geo_ids_are_left_empty(feed_html: str) -> None:
    """🔴 Чужих гео-id ми не вигадуємо — лишається сама назва міста.

    Дедуплікація порівнює саме id (`app/dedup/signals.py`), і число з нумерації
    AUTO.RIA означало б «збіглися лічильники», а не «те саме місто». Рішення
    #812 звузило дедуп джерелом саме через це; лишати тут порожнечу — його
    друга половина.
    """
    for offer in parse_feed(feed_html)[0]:
        assert offer.location.region_id is None
        assert offer.location.city_id is None
        assert offer.location.district_id is None
        assert offer.category_id is None


# ─────────────────────────────── фото ───────────────────────────────


def test_photos_come_from_the_card_markup(feed_html: str) -> None:
    """Фото беруться з розмітки картки — рівно ті посилання, що в ній стоять.

    У `<picture>` лежать два справжні посилання на ту саму картинку: `webp` у
    `<source srcset>` і `jpg` у `<img src>`. Обидва — законні URL, обидва
    доходять до CDN незміненими, і порядок у них той, у якому сайт сам віддав
    перевагу формату.
    """
    offer = _by_id(parse_feed(feed_html)[0], 39879481)
    assert [photo.link_template for photo in offer.photos] == [
        "https://cdn1.riastatic.com/photosnew/auto/photo/iveco_daily__642660056bx.webp",
        "https://cdn1.riastatic.com/photosnew/auto/photo/iveco_daily__642660056bx.jpg",
    ]


def test_every_offer_has_photos_and_none_are_invented(feed_html: str) -> None:
    """Фото має кожна картка, і жодне посилання не добудоване рядком.

    🔴 Розміру в URL AUTO.RIA немає — ні плейсхолдера `{width}`, ні підставленого
    числа від нас. `380x250` у картці — це атрибути `<img>`, а не частина
    посилання; вигадати з них URL означало б попросити в CDN те, чого сайт не
    давав.
    """
    offers, _ = parse_feed(feed_html)
    assert len(offers) == 3
    for offer in offers:
        assert offer.photos, f"картка {offer.id} лишилась без фото"
        for photo in offer.photos:
            assert photo.link_template.startswith("https://cdn")
            assert "riastatic.com" in photo.link_template
            assert "{width}" not in photo.link_template
            assert "{height}" not in photo.link_template


def test_photo_urls_survive_rendering_unchanged(feed_html: str) -> None:
    """🔴 Головне твердження задачі: посилання AUTO.RIA доходить до CDN як є.

    Саме на цьому стояло обмеження першої версії («`PhotoFetcher` знає рівно
    шаблон OLX»), і саме воно не витримало перевірки кодом: `render_photo_url` —
    чиста заміна підрядків, тож URL без плейсхолдерів вона не чіпає. Тест
    прибиває це до підлоги: якщо колись фетчер почне вимагати шаблон, впаде
    тут, а не мовчки в проді.
    """
    offer = _by_id(parse_feed(feed_html)[0], 40213930)
    for photo in offer.photos:
        rendered = render_photo_url(photo.link_template, width=200, height=200)
        assert rendered == photo.link_template
        assert photo.url() == photo.link_template


def test_placeholder_photos_never_reach_the_offer(feed_html: str) -> None:
    """🔴 Шаблонні `{webpSrc}` / `{imgSrc}` не долітають до жодного оголошення.

    Та сама пастка, що з `data-advertisement-id="{id}"`: клієнтський шаблон
    картки несе три `<img>` із плейсхолдерами замість посилань. Сама картка
    оголошенням не стає, але перевірка тут окрема й навмисна — записаний у
    `listing_photos` плейсхолдер не «не спрацював би», а крутився б у черзі
    хешування до вичерпання спроб, щоразу пишучи `phash_error`.
    """
    # Плейсхолдери у фікстурі справді є — інакше тест був би вічно зеленим.
    assert "{webpSrc}" in feed_html and "{imgSrc}" in feed_html

    for offer in parse_feed(feed_html)[0]:
        for photo in offer.photos:
            assert "{" not in photo.link_template
            assert not photo.link_template.startswith("data:")


@pytest.mark.parametrize(
    "src",
    [
        "{webpSrc}",
        "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==",
        "/photosnew/relative.jpg",
        "",
    ],
)
def test_non_http_photo_sources_are_dropped(feed_html: str, src: str) -> None:
    """Плейсхолдер, `data:`-URI, відносний шлях і порожнеча — не фото.

    Перевіряється підміною `src` у справжній картці: так тест ловить саме
    відсів, а не відсутність розмітки.
    """
    import re

    mutated = re.sub(
        r'(<img width="380" height="250"[^>]*?)src="[^"]*"',
        lambda match: match.group(1) + f'src="{src}"',
        feed_html,
        count=1,
    )
    offer = _by_id(parse_feed(mutated)[0], 39879481)
    assert [photo.link_template for photo in offer.photos] == [
        "https://cdn1.riastatic.com/photosnew/auto/photo/iveco_daily__642660056bx.webp",
    ]


def test_photos_do_not_include_card_icons(feed_html: str) -> None:
    """Беремо лише блок `ticket-photo`, а не всі `<img>` секції.

    У картці є й інші картинки (значки, іконки рівня продавця). Якби межу не
    звузили, у `listing_photos` лягали б логотипи — і дедуплікація рівняла б
    оголошення за однаковою іконкою.
    """
    for offer in parse_feed(feed_html)[0]:
        for photo in offer.photos:
            assert "/photosnew" in photo.link_template


# ─────────────────────────────── VIN ───────────────────────────────


def test_vin_lands_in_raw_in_the_shape_parse_vin_reads(feed_html: str) -> None:
    """🔴 VIN із картки доходить до `parse_vin` — тим самим ключем, що в OLX.

    VIN у продукті читають рівно одним шляхом:
    `parse_vin(listing.raw["params"])` (`app/services/vehicle_report.py`). Тому
    перевіряється не «в `raw` щось є», а те, що штатний читач його дістає.
    """
    offer = _by_id(parse_feed(feed_html)[0], 39879481)
    assert parse_vin(offer.raw.get("params")) == "ZCFCL35A405461141"
    # VIN — перший запис списку; поряд із ним у тому ж діалекті лежать рік і
    # пробіг (їх читає відсів, `app/autoria/matching.py`), і саме тому тут
    # перевіряється запис, а не весь список цілком.
    assert {"key": VIN_PARAM_KEY, "value": "ZCFCL35A405461141"} in offer.raw["params"]


def test_masked_vin_is_not_stored_at_all(feed_html: str) -> None:
    """🔴 Затертий VIN (`WVGZZZCRxTDxxxx50`) не лягає в `raw` ніяк.

    У промо-картці нового авто AUTO.RIA показує VIN **замаскованим** —
    позначка `label-vin`. Його не можна ні «дочистити», ні покласти як є:
    звіт за неповним VIN гірший за відсутність звіту, а `raw_vin` віддав би
    маску звіту як «вказано сміття» — тобто інше твердження, ніж правда.
    Тому ключа `vin_number` тут просто немає, і `parse_vin` читає це як «не
    вказано».
    """
    # Маска у фікстурі справді є — інакше тест перевіряв би порожнечу.
    assert "WVGZZZCRxTDxxxx50" in feed_html

    offer = _by_id(parse_feed(feed_html)[0], 2075973)
    assert parse_vin(offer.raw.get("params")) is None
    assert raw_vin(offer.raw.get("params")) is None
    # Ключа немає зовсім — не порожній рядок і не маска. Решта `params`
    # (рік, пробіг) до VIN стосунку не має й лишається на місці.
    assert VIN_PARAM_KEY not in {param["key"] for param in offer.raw.get("params", [])}


def test_offer_without_vin_keeps_raw_minimal(feed_html: str) -> None:
    """Картка без позначки VIN не отримує ключа `vin_number` — жодного сурогату.

    Решта `params` при цьому лишається: рік і пробіг у цій картці є, і до
    відсутності VIN вони стосунку не мають.
    """
    offer = _by_id(parse_feed(feed_html)[0], 40213930)
    assert offer.raw["id"] == 40213930
    assert raw_vin(offer.raw.get("params")) is None


def test_vin_goes_through_the_single_validator(feed_html: str) -> None:
    """Сміття в позначці VIN відсіює `normalize_vin`, а не власна перевірка.

    Другого валідатора VIN у проєкті бути не може (`app/core/vin.py`,
    `app/services/bidfax_import.py`), тож парсер не має права пом'якшити форму
    навіть для «майже VIN-а»: 16 знаків, літера `O`, порожнеча — усе це не VIN.
    """
    import re

    for bogus in ("ZCFCL35A40546114", "ZCFCL35A4O546114O", "  ", "немає"):
        mutated = re.sub(
            r'<span class="vin-code">[^<]*</span>',
            f'<span class="vin-code"> {bogus} </span>',
            feed_html,
            count=1,
        )
        offer = _by_id(parse_feed(mutated)[0], 39879481)
        assert raw_vin(offer.raw.get("params")) is None, f"{bogus!r} прийняли за VIN"


def test_vin_is_normalised_not_taken_verbatim(feed_html: str) -> None:
    """Регістр і пробіли по краях приводяться — це робить `normalize_vin`."""
    import re

    mutated = re.sub(
        r'<span class="vin-code">[^<]*</span>',
        '<span class="vin-code">   zcfcl35a405461141   </span>',
        feed_html,
        count=1,
    )
    offer = _by_id(parse_feed(mutated)[0], 39879481)
    assert parse_vin(offer.raw["params"]) == "ZCFCL35A405461141"


def test_fields_do_not_leak_between_cards(feed_html: str) -> None:
    """⚠️ Картка без поля лишається без поля, а не бере його в сусідки.

    Частина регулярок розбору працює з `re.DOTALL` (опис і місто — багаторядкові),
    а межа картки — це початок **наступної** секції. Якби межу поставили
    неточно, картка без опису мовчки підхопила б чужий: помилка, яка не падає, а
    підмінює дані в сповіщенні. Тут опис першої картки вирізається, і
    перевіряється, що він став порожнім, а сусідні не змінились.
    """
    import re

    first = feed_html.find('<section class="ticket-item ')
    second = feed_html.find('<section class="ticket-item ', first + 10)
    without_description = re.sub(
        r'<p class="descriptions-ticket">.*?</p>', "", feed_html[first:second], flags=re.DOTALL
    )
    mutated = feed_html[:first] + without_description + feed_html[second:]

    offers, _ = parse_feed(mutated)
    assert _by_id(offers, 39879481).description == ""
    # Сусідки лишились при своєму — тобто вирізали саме те, що збиралися.
    assert _by_id(offers, 40213930).description.startswith("Телескопічний навантажувач")


def test_has_next_follows_pagination(feed_html: str, feed_empty: str) -> None:
    """«Є наступна» береться з посилання «Вперед →», а не з кількості карток."""
    assert parse_feed(feed_html)[1] is True
    assert parse_feed(feed_empty)[1] is False


def _by_id(offers: list[Offer], offer_id: int) -> Offer:
    matched = [offer for offer in offers if offer.id == offer_id]
    assert matched, f"у фікстурі немає оголошення {offer_id}"
    return matched[0]


# ─────────────── рік і пробіг: ознаки, за якими відсіваємо ───────────────


def test_year_and_mileage_land_in_raw_in_olx_dialect(feed_html: str) -> None:
    """🔴 Рік і пробіг доїжджають до відсіву — тим самим вушком, що й VIN.

    Читає їх `app/autoria/matching.py`, і читає рівно як `params[]` у діалекті
    OLX: власних полів під них в `Offer` немає навмисно (`Offer` спільний з
    OLX). Ключі **короткі** — `motor_year`, а не `filter_float_motor_year`:
    довгі належать простору імен *фільтрів пошуку*.
    """
    offer = _by_id(parse_feed(feed_html)[0], 39879481)
    params = offer.raw["params"]
    assert {"key": YEAR_PARAM_KEY, "value": 2021} in params
    # 🔴 Тисячі кілометрів, як у `motor_mileage_thou` в OLX: у картці «258 тис. км».
    # Число 258000 тут означало б помилку рівно в тисячу разів.
    assert {"key": MILEAGE_PARAM_KEY, "value": 258} in params


def test_mileage_is_a_number_not_a_display_string(feed_html: str) -> None:
    """Значення — число, а не «258 тис. км»: читачеві нічого доразбирати."""
    for offer in parse_feed(feed_html)[0]:
        for param in offer.raw.get("params", []):
            if param["key"] in (YEAR_PARAM_KEY, MILEAGE_PARAM_KEY):
                assert isinstance(param["value"], int), param


def test_thousands_separator_in_mileage_is_handled(feed_html: str) -> None:
    """Розряди в пробігу розділені пробілом — і звичайним, і нерозривним."""
    import re

    for space in (" ", "\xa0"):
        mutated = re.sub(
            r'(<li class="item-char js-race"><i[^>]*></i>)[^<]*',
            rf"\g<1> 1{space}258 тис. км ",
            feed_html,
            count=1,
        )
        offer = _by_id(parse_feed(mutated)[0], 39879481)
        assert {"key": MILEAGE_PARAM_KEY, "value": 1258} in offer.raw["params"]


def test_car_without_mileage_gets_no_mileage_key(feed_html: str) -> None:
    """🔴 «без пробігу» — це не нуль, і нулем воно стати не має права.

    Нове авто в стрічці показує «без пробігу» замість числа. Записати туди `0`
    означало б стверджувати виміряний нульовий пробіг — і такий запис пройшов
    би фільтр «пробіг до 50 тис.» як справжній. Ключа просто немає, і відсів
    прочитає це як «ознаки немає» (тобто **не збіг**, коли фільтрують пробігом).
    """
    assert "без пробігу" in feed_html
    offer = _by_id(parse_feed(feed_html)[0], 2075973)
    assert MILEAGE_PARAM_KEY not in {param["key"] for param in offer.raw.get("params", [])}
    # Рік при цьому на місці — відсутня одна ознака не забирає решту.
    assert {"key": YEAR_PARAM_KEY, "value": 2026} in offer.raw["params"]


def test_year_comes_from_the_attribute_not_from_the_title(feed_html: str) -> None:
    """Рік береться з `data-year`, а не виколупується з назви.

    У назві «JCB 531-70 2020 в Києві» чисел три, і два з них — не рік. Тест
    ламається мутацією: підміна атрибута має змінити результат, підміна назви —
    ні.
    """
    offer = _by_id(parse_feed(feed_html)[0], 40213930)
    assert {"key": YEAR_PARAM_KEY, "value": 2020} in offer.raw["params"]

    mutated = feed_html.replace('data-year="2020"', 'data-year="1998"', 1)
    offer = _by_id(parse_feed(mutated)[0], 40213930)
    assert {"key": YEAR_PARAM_KEY, "value": 1998} in offer.raw["params"]
