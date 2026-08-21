"""Живі запити в OLX. **Вимкнені за замовчуванням.**

`make test` не має стукати в чужий продакшн, тому маркер `live` виключений у
`addopts` (`pyproject.toml`). Запустити свідомо:

```bash
make test-live                     # або
docker compose run --rm api pytest -m live -v
```

Навіщо вони взагалі потрібні, якщо є офлайн-тести проти зразків: зразки
доводять, що ми **правильно розбираємо** збережений JSON, і нічого не кажуть
про те, чи клієнт узагалі живий. Схема OLX неофіційна й може змінитися будь-коли
без попередження — ось цей файл і є тим детектором. Тестів свідомо мало
(близько десятка запитів із паузами), щоб перевірка була дешевою для OLX.

⚠️ Очікувано крихкі: конкретні id колись зникнуть, а WAF може відповісти 403 з
іншої країни (розвідка робилася з українського IP; чи ріже CloudFront
закордонні — не перевірено, див. «Відкриті питання», п.10).
"""

from __future__ import annotations

import pytest

from app.olx import OfferLiveness, OlxClient
from app.olx.client import _OFFERS_PATH
from app.olx.errors import OlxBadRequestError
from app.olx.links import encode_offer_id, parse_offer_id
from app.olx.models import SearchPage
from app.olx.params import build_search_params
from app.schemas.dictionary import CategoryFilterKind, CategoryFilterValueType
from app.schemas.filter import FilterParams, SortBy

pytestmark = pytest.mark.live

#: Категорія «Смартфони / мобільні телефони» — найжвавіша з перевірених (§6.4).
SMARTPHONES_CATEGORY = 85

#: Id із розвідки (§7): сусідні оголошення, створені в ту саму секунду рік тому.
#: Одне зникло (410), сусіднього не існувало ніколи (404).
GONE_OFFER_ID = 893603830
NEVER_EXISTED_OFFER_ID = 1

#: Категорії з перевіреними категорійними фільтрами (§4.3). «Продаж будинків» —
#: житлова площа, «Легкові автомобілі» — рік випуску, пробіг, об'єм двигуна.
HOUSES_FOR_SALE_CATEGORY = 1602
CARS_CATEGORY = 108
#: «Оренда та прокат» — категорія, у якої `metadata.filters` немає взагалі.
RENT_AND_HIRE_CATEGORY = 3428

#: Київська область і Київ — найстабільніші id гео-довідника (§4.1).
KYIV_REGION = 25
KYIV_CITY = 268
#: Скільки міст було в Київській області 13.08.2026. Точного збігу не чекаємо —
#: перевіряємо лише, що це «тисяча з чимось», а не обрізані 30.
KYIV_REGION_CITIES = 1189


async def test_live_search_returns_parsable_offers() -> None:
    """Клієнт живий: справжня видача розбирається в наші моделі без винятків."""
    params = FilterParams(category_id=SMARTPHONES_CATEGORY, sort_by=SortBy.CREATED_AT_DESC)

    async with OlxClient() as olx:
        page = await olx.search(params, limit=5)

    assert page.offers, "органічна видача не має бути порожньою"
    # `limit` стосується лише органіки — промо приходять понад нього (§3.4).
    assert len(page.offers) <= 5
    assert page.visible_total_count and page.visible_total_count > len(page.offers)

    for offer in page.offers:
        assert offer.id > 0
        assert offer.url.startswith("https://")
        assert offer.title
        assert offer.category_id == SMARTPHONES_CATEGORY
        assert offer.created_time is not None
        # Ціна може бути відсутня (вакансії) — але не в цій категорії.
        assert offer.price is not None


async def test_live_offer_liveness_states() -> None:
    """Три стани `GET /offers/{id}/` — 200 / 410 / 404 — і досі різні (§7)."""
    params = FilterParams(category_id=SMARTPHONES_CATEGORY, sort_by=SortBy.CREATED_AT_DESC)

    async with OlxClient() as olx:
        page = await olx.search(params, limit=1)
        active = await olx.check_offer(page.offers[0].id)
        gone = await olx.check_offer(GONE_OFFER_ID)
        unknown = await olx.check_offer(NEVER_EXISTED_OFFER_ID)

    assert active.liveness is OfferLiveness.ACTIVE
    assert active.offer is not None and active.offer.status == "active"
    # 410: оголошення точно існувало й зникло. Якщо тут раптом 404 — OLX змінив
    # поведінку, і трекінг стану доведеться переглядати.
    assert gone.liveness is OfferLiveness.GONE
    assert unknown.liveness is OfferLiveness.UNKNOWN


async def test_live_geo_dictionary_is_not_truncated() -> None:
    """Довідник міст приїжджає **повністю**, а не першими 30 записами (§4.1).

    Це той збій, який неможливо помітити з відповіді: обрізаний список має
    рівно такий самий вигляд, як повний. Офлайн-тести перевіряють нашу
    механіку подвоєння `limit`; цей — що сам OLX усе ще на неї реагує.
    """
    async with OlxClient() as olx:
        regions = await olx.fetch_regions()
        cities = await olx.fetch_cities(KYIV_REGION)
        districts = await olx.fetch_districts(KYIV_CITY)

    assert len(regions) == 25, "областей в Україні 25 — інша кількість означає зміну в OLX"
    assert {region.id for region in regions} >= {KYIV_REGION}

    assert len(cities) > 30, "довідник обрізано до дефолтної сторінки — `limit` не спрацював"
    # Порядок величини, а не точне число: села в OLX додають і прибирають.
    assert abs(len(cities) - KYIV_REGION_CITIES) < 300, len(cities)
    kyiv = next(city for city in cities if city.id == KYIV_CITY)
    assert kyiv.has_districts is True

    assert len(districts) == 10, "у Києва 10 районів"
    assert {district.city_id for district in districts} == {KYIV_CITY}


async def test_live_category_tree_is_still_in_the_html() -> None:
    """Дерево категорій усе ще вишкрібається з HTML (§4.2).

    Найкрихкіше місце всієї задачі: окремого API немає, і будь-який реліз
    фронтенду OLX може прибрати `__PRERENDERED_STATE__`. Якщо цей тест упав —
    працює снімок у `app/olx/data/categories.json`, але оновлювати його вже
    нічим, і треба шукати нове джерело.
    """
    async with OlxClient() as olx:
        categories = await olx.fetch_categories()

    assert len(categories) > 2000, f"дерево схудло до {len(categories)} — розбір зламався?"
    top_level = [category for category in categories if category.parent_id is None]
    assert len(top_level) == 16, "категорій верхнього рівня в OLX 16"
    # Назви саме українською — заради цього дерево й береться з HTML (§2.3).
    assert "Нерухомість" in {category.name for category in top_level}


# ─────────────────────── категорійні фільтри (§4.3) ───────────────────────
# Розвідка #462 встановила три речі, на яких стоятиме динамічна форма фільтрів.
# Кожна може зникнути з релізом OLX, і жодну не видно з офлайн-зразків — тому
# вони тут, а не в `test_parsing.py`.


async def test_live_category_filters_are_still_described() -> None:
    """`return_filters=true` усе ще віддає опис, який розбирається в наш `kind` (§4.3.2).

    Перевіряються три префікси імені разом із трьома різними сирими типами —
    саме їхнє поєднання й дає `kind`, тобто це тест на всю таблицю
    нормалізації одразу. Плюс пастка `filter_enum_price`: OLX оголошує два
    фільтри ціни з однаковим лейблом, а фільтрує лише `filter_float_price`.
    """
    async with OlxClient() as olx:
        filters = await olx.fetch_category_filters(HOUSES_FOR_SALE_CATEGORY)

    assert len(filters) > 10, f"опис фільтрів схуд до {len(filters)} — набір категорії змінився?"

    by_name = {item.name: item for item in filters}
    assert by_name["filter_float_total_area"].kind is CategoryFilterKind.RANGE
    assert by_name["filter_float_total_area"].value_type is CategoryFilterValueType.FLOAT
    assert by_name["filter_enum_heating"].kind is CategoryFilterKind.SELECT
    assert by_name["filter_enum_heating"].values, "у select мають бути допустимі значення"
    assert by_name["filter_bool_commission"].kind is CategoryFilterKind.BOOL
    # Робочий фільтр ціни лишається, оголошена пустишка — ні.
    assert "filter_float_price" in by_name
    assert "filter_enum_price" not in by_name


async def test_live_category_without_filters_is_not_an_error() -> None:
    """Категорія без `metadata.filters` — усе ще нормальна відповідь, а не збій (§4.3.6).

    Наївний `metadata["filters"]` тут падав би з `KeyError`, і саме цей стан
    неможливо побачити з офлайн-зразка: якщо OLX почне віддавати таким
    категоріям порожній список — нічого не зміниться, а якщо перестане
    віддавати опис усім — це помітить попередній тест.
    """
    async with OlxClient() as olx:
        filters = await olx.fetch_category_filters(RENT_AND_HIRE_CATEGORY)

    assert filters == ()


async def test_live_category_filters_actually_narrow_the_search() -> None:
    """Описаний фільтр справді фільтрує — критерій §3.1, а не код 200 (§4.3.4).

    Саме та перевірка, яку неможливо замінити офлайн-зразком: опис фільтра — це
    обіцянка OLX, а не гарантія. Числа не фіксуються (видача живе), фіксується
    напрямок: звуження має зменшувати `visible_total_count`.
    """
    base = FilterParams(category_id=HOUSES_FOR_SALE_CATEGORY)
    # Ключі з `:` і `[]` не можна передати як kwargs — лише через модель.
    large = FilterParams.model_validate(
        {"category_id": HOUSES_FOR_SALE_CATEGORY, "filter_float_total_area:from": 200}
    )
    recent_cars = FilterParams.model_validate(
        {"category_id": CARS_CATEGORY, "filter_float_motor_year:from": 2020}
    )

    async with OlxClient() as olx:
        base_page = await olx.search(base, limit=1)
        large_page = await olx.search(large, limit=1)
        cars_base = await olx.search(FilterParams(category_id=CARS_CATEGORY), limit=1)
        cars_page = await olx.search(recent_cars, limit=1)

    assert base_page.visible_total_count and large_page.visible_total_count
    assert large_page.visible_total_count < base_page.visible_total_count, (
        "filter_float_total_area:from перестав фільтрувати — параметр ігнорується?"
    )
    assert cars_base.visible_total_count and cars_page.visible_total_count
    assert cars_page.visible_total_count < cars_base.visible_total_count, (
        "filter_float_motor_year:from перестав фільтрувати"
    )


async def test_live_unknown_filter_name_is_rejected_loudly() -> None:
    """Одруківка в імені категорійного фільтра дає 400, а не тишу (§4.3.1).

    Це виняток із §3.2, і на ньому тримається вся стратегія валідації: імена
    можна не звіряти самим, бо їх звіряє OLX. Якщо цей тест колись почне
    падати з «несподівано 200» — валідацію імен доведеться переносити до нас.
    """
    typo = FilterParams.model_validate(
        {"category_id": HOUSES_FOR_SALE_CATEGORY, "filter_float_total_are:from": 200}
    )
    # Фільтр існує, але належить іншій категорії — теж 400.
    foreign = FilterParams.model_validate(
        {"category_id": SMARTPHONES_CATEGORY, "filter_float_total_area:from": 100}
    )

    async with OlxClient() as olx:
        with pytest.raises(OlxBadRequestError, match="Dynamic filters not applicable"):
            await olx.search(typo, limit=1)
        with pytest.raises(OlxBadRequestError, match="Dynamic filters not applicable"):
            await olx.search(foreign, limit=1)


async def test_live_unknown_filter_value_stays_silent() -> None:
    """А от невідоме **значення** — це 200 і порожня видача (§4.3.1).

    Зворотний бік попереднього тесту й головна причина звіряти значення
    `filter_enum_*` зі списком на нашому боці: користувач не побачить помилки,
    він побачить фільтр, який ніколи нічого не знаходить.
    """
    bogus = FilterParams.model_validate(
        {"category_id": CARS_CATEGORY, "filter_enum_fuel_type": "999999"}
    )

    async with OlxClient() as olx:
        page = await olx.search(bogus, limit=1)

    assert page.offers == ()
    assert page.visible_total_count == 0


# ─────────────────────── мультизначні параметри (§3.5) ───────────────────────
# Уся місія стоїть на одному припущенні: масив приймає лише `filter_enum_*`,
# скалярні top-level параметри — ні. Живе лише в docs/olx-api/README.md і в
# зразках розвідки (#470) — якщо OLX колись змінить поведінку, дізнаємось від
# користувача. §4.3.3 уже живою перевіркою зафіксувала, що індекс для
# `filter_enum_state` необов'язковий — тут це не дублюється.

#: Львів — другий стабільний id геодовідника поруч із KYIV_CITY (§4.1, §3.5.3).
LVIV_CITY = 176

#: Apple / Google — дві марки з розвідки §3.5.1, обидві живі на кат. 85.
APPLE_MANUFACTURER = "2065"
GOOGLE_MANUFACTURER = "2075"


async def test_live_indexed_array_on_scalar_param_is_rejected_loudly() -> None:
    """`city_id[0]=..&city_id[1]=..` — 400 `array given`, а не тиша (§3.5.2).

    Це головний запобіжник місії: `city_id` (як і решта top-level параметрів,
    крім `filter_enum_*`) — строго скаляр. Якщо OLX колись почне приймати тут
    масив мовчки — саме цей тест підхопить зміну поведінки.
    """
    query = {"city_id[0]": str(KYIV_CITY), "city_id[1]": str(LVIV_CITY)}

    async with OlxClient() as olx:
        with pytest.raises(OlxBadRequestError) as excinfo:
            await olx._get_json(_OFFERS_PATH, query)

    # Причина 400 лежить не в `error.detail` (то узагальнене "Data validation
    # error occurred"), а глибше — в `error.validation[].detail` (§3.5.2).
    # `body_excerpt` обрізаний до 300 символів (`_BODY_EXCERPT_LIMIT`), тому
    # шукаємо початок фрази, а не повний текст "...array given.".
    assert excinfo.value.status_code == 400
    assert "Submitted data was expected" in excinfo.value.body_excerpt


async def test_live_indexed_array_on_filter_enum_matches_both_values() -> None:
    """`filter_enum_mobile_phone_manufacturer[0..1]` — справжній масив, семантика OR (§3.5.1).

    Єдина родина параметрів, що приймає індексовану форму: 200, і в `data[]`
    трапляються оголошення обох марок одразу — не лише останньої, як було б
    при повтореному скалярному ключі (§3.5.1). Точні лічильники не
    перевіряються навмисно: видача дрейфує на кілька оголошень за секунди
    між запитами (див. докстрінг задачі #477).
    """
    params = FilterParams.model_validate(
        {
            "category_id": SMARTPHONES_CATEGORY,
            "filter_enum_mobile_phone_manufacturer[0]": APPLE_MANUFACTURER,
            "filter_enum_mobile_phone_manufacturer[1]": GOOGLE_MANUFACTURER,
        }
    )

    query = build_search_params(params, limit=50, offset=0)

    async with OlxClient() as olx:
        payload = await olx._get_json(_OFFERS_PATH, query)

    page = SearchPage.from_api(payload, limit=50, offset=0)
    manufacturers = {
        param.get("value", {}).get("key")
        for offer in page.offers
        for param in offer.raw.get("params", [])
        if isinstance(param, dict) and param.get("key") == "mobile_phone_manufacturer"
    }
    assert manufacturers >= {APPLE_MANUFACTURER, GOOGLE_MANUFACTURER}, (
        f"очікували обидві марки в data[], отримали {manufacturers}"
    )


# ─────────────────────────── радіус пошуку (§3.6) ───────────────────────────
# Розвідка #538: `distance` — єдина з п'яти перевірених назв, що справді
# змінює вибірку. Решта (`dist`, `radius`, `search[dist]`, `d`) дають 200 і
# тиху відсутність ефекту — рівно пастка §3.2. Ці тести фіксують і сам
# параметр, і те, що він валідується строго; офлайн-зразок такого не покаже.

#: Значення з випадайки «Відстань» самого OLX (км). API приймає й будь-яке
#: інше ціле ≥ 0, але саме ці числа бачить користувач вебу.
NEAR_DISTANCE_KM = 5
FAR_DISTANCE_KM = 100

#: Назви, які виглядають правдоподібно й **не працюють** (§3.6.1).
IGNORED_DISTANCE_ALIASES = ("dist", "radius", "d")


async def test_live_distance_widens_the_result_set() -> None:
    """`distance` справді розширює вибірку, і монотонно (§3.6.2).

    Критерій — §3.1: не код 200, а `visible_total_count`. Точні числа не
    фіксуються (видача живе), фіксується напрямок: більший радіус ніколи не
    дає менше оголошень, а `distance=0` дорівнює запиту без радіуса.
    """
    base = {"category_id": str(SMARTPHONES_CATEGORY), "city_id": str(KYIV_CITY), "limit": "1"}

    async with OlxClient() as olx:
        no_radius = await olx._get_json(_OFFERS_PATH, base)
        zero = await olx._get_json(_OFFERS_PATH, {**base, "distance": "0"})
        near = await olx._get_json(_OFFERS_PATH, {**base, "distance": str(NEAR_DISTANCE_KM)})
        far = await olx._get_json(_OFFERS_PATH, {**base, "distance": str(FAR_DISTANCE_KM)})

    counts = [_visible_total(page) for page in (no_radius, zero, near, far)]
    assert all(count is not None for count in counts), (
        f"очікували непорожні лічильники, отримали {counts}"
    )
    plain, at_zero, at_near, at_far = (count for count in counts if count is not None)
    # `distance=0` — це «тільки моє місто», тобто те саме, що й без параметра.
    assert at_zero == plain, f"distance=0 змінив вибірку: {at_zero} проти {plain}"
    assert plain < at_near < at_far, (
        f"distance перестав розширювати вибірку монотонно: {plain} → {at_near} → {at_far}"
    )


async def test_live_distance_aliases_are_still_silently_ignored() -> None:
    """`dist` / `radius` / `d` — 200 і жодного ефекту (§3.6.1, пастка §3.2).

    Саме той тест, що виправдовує наявність усієї §3.6: у вебі радіус
    записаний як `search[dist]`, і спокуса назвати параметр `dist` велика.
    Якщо цей тест колись почне падати — OLX додав аліас, і це знахідка.
    """
    base = {"category_id": str(SMARTPHONES_CATEGORY), "city_id": str(KYIV_CITY), "limit": "1"}

    async with OlxClient() as olx:
        plain = _visible_total(await olx._get_json(_OFFERS_PATH, base))
        ignored = {
            alias: _visible_total(
                await olx._get_json(_OFFERS_PATH, {**base, alias: str(FAR_DISTANCE_KM)})
            )
            for alias in IGNORED_DISTANCE_ALIASES
        }

    assert plain
    assert ignored == dict.fromkeys(IGNORED_DISTANCE_ALIASES, plain), (
        f"якийсь із аліасів раптом запрацював: {ignored}, база {plain}"
    )


async def test_live_distance_without_city_is_rejected_loudly() -> None:
    """Радіус без міста — 400, а не тиша (§3.6.3).

    Другий після категорійних фільтрів (§4.3.1) виняток із §3.2: цей top-level
    параметр OLX валідує сам. На цьому стоїть рішення не ходити в OLX по
    завідомо неможливий запит — зв'язок «радіус вимагає місто» можна
    перевірити в нас. `region_id` як якір не годиться теж.
    """
    no_geo = {"category_id": str(SMARTPHONES_CATEGORY), "limit": "1", "distance": "50"}
    region_only = {**no_geo, "region_id": str(KYIV_REGION)}

    async with OlxClient() as olx:
        for query in (no_geo, region_only):
            with pytest.raises(OlxBadRequestError) as excinfo:
                await olx._get_json(_OFFERS_PATH, query)
            assert excinfo.value.status_code == 400
            assert "Distance without location not allowed" in excinfo.value.body_excerpt


async def test_live_link_decoding_matches_real_offer_ids() -> None:
    """Схема кодування id у публічному URL ще та сама — головний детектор.

    Офлайн-тести доводять лише, що ми правильно розбираємо **збережений**
    корпус. Якщо OLX колись змінить алфавіт кодування, зловити це можна
    тільки так: беремо свіжу видачу, і для кожного оголошення звіряємо id,
    який дає розбір його ж `url`, з id із тіла відповіді.

    Живої видачі тут достатньо, і це навмисно дешевше за окремий
    `check_offer()` на кожне оголошення: пари `url`/`id` вже лежать в одній
    відповіді, і зайвих запитів у чужий продакшн не треба.
    """
    params = build_search_params(FilterParams(category_id=SMARTPHONES_CATEGORY))

    async with OlxClient() as olx:
        payload = await olx._get_json(_OFFERS_PATH, {**params, "limit": "30"})

    offers = payload["data"] if isinstance(payload, dict) else []
    assert offers, "видача порожня — звіряти нема на чому"

    for offer in offers:
        url, offer_id = offer["url"], offer["id"]
        assert parse_offer_id(url) == offer_id, (
            f"розбір {url} дав інший id, ніж {offer_id}: схема кодування OLX змінилася"
        )
        # І зворотний бік: id має кодуватися рівно в той код, що в URL.
        assert f"-ID{encode_offer_id(offer_id)}.html" in url


async def test_live_decoded_id_resolves_via_check_offer() -> None:
    """Id, дістаний із посилання, справді резолвиться в OLX.

    Найближче до сценарію користувача: людина вставляє посилання, ми дістаємо
    з нього id і йдемо ним у API. Оголошення беремо зі свіжої видачі, а не
    прибиваємо константою, — інакше тест зламався б, щойно конкретне
    оголошення закриють.
    """
    params = build_search_params(FilterParams(category_id=SMARTPHONES_CATEGORY))

    async with OlxClient() as olx:
        payload = await olx._get_json(_OFFERS_PATH, {**params, "limit": "1"})
        offers = payload["data"] if isinstance(payload, dict) else []
        assert offers, "видача порожня — звіряти нема на чому"

        offer_id = parse_offer_id(offers[0]["url"])
        check = await olx.check_offer(offer_id)

    assert check.liveness is OfferLiveness.ACTIVE
    assert check.offer is not None
    assert check.offer.id == offer_id


def _visible_total(payload: object) -> int | None:
    """`metadata.visible_total_count` — єдине мірило, що параметр спрацював (§3.1)."""
    metadata = payload.get("metadata") if isinstance(payload, dict) else None
    return metadata.get("visible_total_count") if isinstance(metadata, dict) else None
