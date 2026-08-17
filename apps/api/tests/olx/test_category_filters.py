"""Опис фільтрів категорії: нормалізація сирого `metadata.filters`.

Мережі немає — у справжній `OlxClient` підставляється `httpx.MockTransport`
(див. `conftest.py`), а тіла відповідей беруться зі зразків розвідки #462
(`docs/olx-api/samples/filters-*.json`). Тобто перевіряється саме той код,
який ходить у прод, на саме тих даних, які OLX віддав насправді.

**Що тут головне.** Не «розібралося без винятку», а три конкретні пастки, на
кожній з яких форма фільтра намалювала б зламане поле:

1. `filter_enum_price` — OLX його оголошує, але не застосовує (0 результатів);
2. `type: "input"` у фільтра з префіксом `filter_enum_` — це **текстове поле**,
   а не перелік: вирішує тип, а не префікс імені;
3. `values` у `bool` і `salary` — це лейбл і період, а не допустимі значення.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from app.olx import OlxClient, OlxParseError, parse_category_filters
from app.olx.errors import OlxBadRequestError
from app.olx.snapshots import SNAPSHOT_CATEGORY_IDS, load_category_filters
from app.schemas.dictionary import CategoryFilterKind, CategoryFilterValueType
from tests.olx.conftest import FakeOlx, json_response, load_sample

ClientFactory = Callable[..., tuple[OlxClient, FakeOlx]]

#: Категорії зі зразків: продаж будинків і легкові авто — ті самі, на яких
#: розвідка перевіряла фільтри живими запитами (§4.3.4).
HOUSES = 1602
CARS = 108
#: «Оренда та прокат» — категорія, у якої `metadata.filters` немає взагалі.
NO_FILTERS = 3428
#: «Робота» — єдиний зустрінутий `type: "salary"`.
JOBS = 6


# ──────────────────────────── фікстури ────────────────────────────


def sample_filters(sample: str, category_id: int) -> list[dict[str, Any]] | None:
    """`metadata.filters` однієї категорії зі зразка. `None` — ключа немає."""
    categories: dict[str, Any] = load_sample(sample)["categories"]
    filters: list[dict[str, Any]] | None = categories[str(category_id)]["filters"]
    return filters


def olx_response(filters: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Відповідь `/offers/?return_filters=true` навколо опису фільтрів.

    ⚠️ Ключ `filters` **відсутній**, а не порожній, коли фільтрів немає — саме
    так поводиться OLX (§4.3.6), і саме на цьому падав би наївний
    `metadata["filters"]`.
    """
    metadata: dict[str, Any] = {"visible_total_count": 69863, "total_elements": 1000}
    if filters is not None:
        metadata["filters"] = filters
    return {"data": [], "metadata": metadata, "links": {}}


@pytest.fixture
def fetch(make_client: ClientFactory) -> Callable[..., Any]:
    """`fetch_category_filters` поверх зразка — з підставним OLX під ним."""

    async def run(
        sample: str, category_id: int
    ) -> tuple[Any, ...]:  # tuple[OlxCategoryFilter, ...]
        client, _ = make_client(
            json_response(200, olx_response(sample_filters(sample, category_id)))
        )
        return await client.fetch_category_filters(category_id)

    return run


def by_name(filters: tuple[Any, ...]) -> dict[str, Any]:
    return {item.name: item for item in filters}


def snapshot_of(category_id: int) -> dict[str, Any]:
    """Фільтри категорії із закоміченого снімка, за іменами."""
    snapshot = load_category_filters(category_id)
    assert snapshot is not None, f"категорії {category_id} немає в снімку"
    return by_name(snapshot.items)


# ──────────────────────────── сам запит ────────────────────────────


async def test_client_asks_olx_only_for_the_description(make_client: ClientFactory) -> None:
    """Опис фільтрів — це `limit=1` і `return_filters=true`, а не сторінка видачі.

    Оголошення тут не потрібні жодного: платити за 50 записів заради
    `metadata` — це та сама неввічливість, що й зайвий запит.
    """
    client, fake = make_client(
        json_response(200, olx_response(sample_filters("filters-realty", HOUSES)))
    )

    await client.fetch_category_filters(HOUSES)

    params = fake.last_request.url.params
    assert params["category_id"] == str(HOUSES)
    assert params["limit"] == "1"
    assert params["return_filters"] == "true"


async def test_nonexistent_category_is_a_bad_request(make_client: ClientFactory) -> None:
    """`category_id` — єдиний параметр, який OLX валідує строго (§3.2).

    Тобто вигадувати власну перевірку «чи існує категорія» не треба: OLX
    відповідає 400, і сервіс перетворює його на 404.
    """
    client, _ = make_client(json_response(400, {"error": {"detail": "Invalid category"}}))

    with pytest.raises(OlxBadRequestError):
        await client.fetch_category_filters(999_999_999)


async def test_category_id_is_checked_before_the_request(make_client: ClientFactory) -> None:
    client, fake = make_client(json_response(200, olx_response([])))

    with pytest.raises(ValueError, match="category_id"):
        await client.fetch_category_filters(0)

    assert fake.calls == 0, "на явну дурницю не має витрачатися запит до OLX"


# ────────────────────────────── нерухомість ──────────────────────────────


async def test_realty_filters_are_normalized(fetch: Callable[..., Any]) -> None:
    """Категорія 1602: площа, поверховість, опалення, «Без комісії».

    Один тест на всі три префікси імені навмисно: саме їхнє поєднання з `type`
    і дає наш `kind`, і перевіряти їх нарізно означає не перевірити правило.
    """
    filters = by_name(await fetch("filters-realty", HOUSES))

    area = filters["filter_float_total_area"]
    assert area.kind is CategoryFilterKind.RANGE
    assert area.value_type is CategoryFilterValueType.FLOAT
    assert area.label == "Общая площадь"
    # `unit` API віддає там само, де й HTML, — заради цього поля не варто було
    # б лізти в сторінку на 3.3 МБ.
    assert area.unit == "м²"
    assert area.suggested_ranges[:3] == (20, 30, 40)
    assert area.values == (), "у діапазону не буває переліку значень"

    heating = filters["filter_enum_heating"]
    assert heating.kind is CategoryFilterKind.SELECT
    assert heating.value_type is CategoryFilterValueType.STRING
    assert ("centralized", "Централизованное") in [
        (value.value, value.label) for value in heating.values
    ]

    assert filters["filter_enum_appliances"].kind is CategoryFilterKind.MULTISELECT

    commission = filters["filter_bool_commission"]
    assert commission.kind is CategoryFilterKind.BOOL
    # ⚠️ Порожньо навмисно: OLX кладе туди лейбл («Без комиссии»), а фільтрує
    # `filter_bool_commission=1` — значення з опису передавати не можна.
    assert commission.values == ()


async def test_declared_but_dead_price_filter_is_dropped(fetch: Callable[..., Any]) -> None:
    """`filter_enum_price` не має дійти до форми — інакше вона намалює зламане поле.

    OLX оголошує два фільтри ціни з однаковим лейблом «Цена», а звужує видачу
    лише `filter_float_price`: `filter_enum_price:from=500000` дає рівно 0
    результатів (§4.3.2).
    """
    realty = by_name(await fetch("filters-realty", HOUSES))
    motors = by_name(await fetch("filters-motors", CARS))

    assert "filter_enum_price" not in realty
    assert "filter_enum_price" not in motors
    assert realty["filter_float_price"].kind is CategoryFilterKind.RANGE
    assert motors["filter_float_price"].kind is CategoryFilterKind.RANGE


async def test_rent_and_sale_have_different_sets(fetch: Callable[..., Any]) -> None:
    """Сестринські категорії описуються по-різному — тому їх і питають окремо.

    В оренди (1760) є `filter_enum_pets`, у продажу (1602) — `filter_bool_eoselia`.
    Це та сама причина, через яку кешувати можна лише вузол, а не піддерево.
    """
    sale = by_name(await fetch("filters-realty", HOUSES))
    rent = by_name(await fetch("filters-realty", 1760))

    assert "filter_bool_eoselia" in sale and "filter_bool_eoselia" not in rent
    assert "filter_enum_pets" in rent and "filter_enum_pets" not in sale
    assert rent["filter_float_kitchen_area"].unit == "м²"


# ──────────────────────────────── авто ────────────────────────────────


async def test_car_filters_cover_year_mileage_and_engine(fetch: Callable[..., Any]) -> None:
    """Категорія 108: рік випуску, пробіг і об'єм двигуна — те, заради чого все це.

    Усі три перевірені живими запитами (§4.3.4): `motor_year:from=2020` звужує
    79 334 → 5 606.
    """
    filters = by_name(await fetch("filters-motors", CARS))

    year = filters["filter_float_motor_year"]
    assert year.kind is CategoryFilterKind.RANGE
    # `integer`, а не `float`: рік — ціле число, і форма має це знати.
    assert year.value_type is CategoryFilterValueType.INTEGER
    assert year.suggested_ranges[:2] == (1930, 1960)

    mileage = filters["filter_float_motor_mileage_thou"]
    assert mileage.kind is CategoryFilterKind.RANGE
    assert mileage.unit == "тис.км."
    assert mileage.suggested_ranges == (10, 50, 100, 200, 500)

    engine = filters["filter_float_motor_engine_size_litre"]
    assert engine.kind is CategoryFilterKind.RANGE
    assert engine.value_type is CategoryFilterValueType.FLOAT
    assert engine.unit == "л."


async def test_enum_prefix_with_input_type_is_a_text_field(fetch: Callable[..., Any]) -> None:
    """`filter_enum_vin_number` — це поле для введення, а не перелік (§4.3.2).

    Головна пастка нормалізації: за префіксом імені це «enum», а насправді
    OLX шукає за підрядком (`filter_enum_modification=sport` → 22 знахідки).
    Тобто вирішує `type`, і саме тому наш `kind` існує окремо від сирого типу.
    """
    filters = by_name(await fetch("filters-motors", CARS))

    for name in ("filter_enum_vin_number", "filter_enum_modification"):
        assert filters[name].kind is CategoryFilterKind.TEXT
        assert filters[name].values == ()

    # Поруч, у тій самій категорії, «справжній» enum лишається переліком.
    assert filters["filter_enum_fuel_type"].kind is CategoryFilterKind.SELECT
    assert filters["filter_enum_car_option"].kind is CategoryFilterKind.MULTISELECT


async def test_broken_value_records_do_not_lose_the_whole_filter(
    fetch: Callable[..., Any],
) -> None:
    """Битий запис у `values` пропускається, решта переліку лишається.

    У зразках довгі переліки обрізані маркером `{"_обрізано": …}` — тобто цей
    тест ще й доводить, що на неповних даних розбір не падає.
    """
    fuel = by_name(await fetch("filters-motors", CARS))["filter_enum_fuel_type"]

    assert [value.value for value in fuel.values] == ["542", "543", "gas", "electro"]
    assert fuel.values[1].label == "Дизель"


# ──────────────────── смартфони: сира відповідь з `return_filters` ────────────────────
# Тут джерело інше, ніж вище: не вирізані `metadata.filters` із `filters-*.json`,
# а **ціла відповідь** `/offers/?return_filters=true` як її віддав OLX
# (`offers-return-filters.json`, категорія 85). Саме на ній видно дублікат ціни:
# у зрізаних зразках його легко не помітити, бо там дивишся на один фільтр.


#: Смартфони / мобільні телефони — категорія зі зразка `offers-return-filters.json`.
PHONES = 85


def phones() -> dict[str, Any]:
    """Фільтри категорії 85, розібрані з **цілої** відповіді OLX, за іменами."""
    return by_name(parse_category_filters(load_sample("offers-return-filters"), category_id=PHONES))


def test_price_is_declared_twice_and_survives_once() -> None:
    """Дублікат ціни знімається: з двох записів лишається рівно один.

    OLX оголошує `filter_enum_price` і `filter_float_price` з **однаковим**
    лейблом («Цена за 1 шт.»). Непрацездатний enum-варіант відкидається
    (§4.3.2), робочий float-варіант лишається — інакше форма намалювала б два
    однакові поля «Ціна», з яких одне завжди давало б порожню видачу.
    """
    filters = phones()

    price = [name for name in filters if name.endswith("price")]
    assert price == ["filter_float_price"], "ціна має лишитися рівно одна"
    assert filters["filter_float_price"].kind is CategoryFilterKind.RANGE


def test_surviving_price_tells_the_form_it_already_has_this_field() -> None:
    """Ціна позначена `form_provided` — форма показує її власними полями.

    Відкинути її зовсім було б неправильно: фільтр робочий, а його опис
    (лейбл, підказки) придатний. Але `price_from`/`price_to` у формі вже є, і
    без цієї ознаки ціна з'явилася б у ній двічі.
    """
    filters = phones()

    assert filters["filter_float_price"].form_provided is True
    # Ціна й стан — обидва вже власні поля форми (§475), решта — ні: це
    # ознака «намальовано окремо», а не загальний прапорець «сховати».
    assert sorted(name for name, item in filters.items() if item.form_provided) == [
        "filter_enum_state",
        "filter_float_price",
    ]


def test_state_is_form_provided_too() -> None:
    """`filter_enum_state` — теж власне поле форми (мультивибір стану, задача #475).

    На відміну від ціни, дубліката тут немає: OLX оголошує стан один раз.
    Прапорець потрібен лише для того, щоб динамічна секція не намалювала
    його вдруге поруч із власним полем форми.
    """
    filters = phones()

    assert filters["filter_enum_state"].form_provided is True
    assert filters["filter_enum_state"].kind is CategoryFilterKind.SELECT


def test_multiple_follows_the_enum_family_not_the_widget_type() -> None:
    """`multiple` йде за префіксом імені, а не за `kind` (§3.5.3).

    Головне тут — `filter_enum_state`: OLX типізує його як `select`, тобто за
    виглядом контролу це «один варіант». Але живою пробою він приймає масив і
    дає рівно суму доданків (`new`=7038 + `used`=66871 = 73909), тож форма має
    право намалювати чекбокси. Вивести це з `kind` неможливо — саме тому
    ознака існує окремо.
    """
    filters = phones()

    state = filters["filter_enum_state"]
    assert state.kind is CategoryFilterKind.SELECT
    assert state.multiple is True, "«select» у OLX — про вигляд, а не про арність"

    assert filters["filter_enum_mobile_phone_manufacturer"].multiple is True
    # А ціна — `filter_float_*`: індексована форма на ній це 400 `array given`.
    assert filters["filter_float_price"].multiple is False


def test_only_enum_prefixed_filters_accept_arrays() -> None:
    """Те саме правило, але на всіх трьох префіксах одразу.

    Розвідка перевіряла не HTTP-код, а `visible_total_count`, і вердикт вийшов
    рівно за родиною імені: масив приймає лише `filter_enum_*`. Для
    `filter_float_*` і `filter_bool_*` індексована форма — 400 (§3.5.2, §3.5.5).
    """
    realty = parse_category_filters(olx_response(sample_filters("filters-realty", HOUSES)))
    everything = {**phones(), **by_name(realty)}

    for name, item in everything.items():
        assert item.multiple is name.startswith("filter_enum_"), name


def test_labels_arrive_in_russian_and_are_passed_through_untouched() -> None:
    """Лейбли російські — і ми їх не чіпаємо (§2.3, §4.3.5).

    Мовою відповіді OLX керувати неможливо, доведено 13 способами. Тому
    свідоме рішення таке: віддати як є, а переклад **додати** окремим полем
    (`label_uk` у схемі), а не підмінити. Тест фіксує саме «як є» — щоб ніхто
    не «полагодив» це машинним перекладом і не зламав зіставлення значень.
    """
    state = phones()["filter_enum_state"]

    assert state.label == "Состояние"
    # Порядок — як віддав OLX, і він теж не «виправляється».
    assert [value.label for value in state.values] == ["Б/у", "Новое"]
    # `value` — те, що поїде в запит; воно не залежить від мови лейбла.
    assert [value.value for value in state.values] == ["used", "new"]


# ───────────────────────────── крайні випадки ─────────────────────────────


@pytest.mark.parametrize("category_id", [NO_FILTERS, 1153])
async def test_category_without_filters_is_an_empty_list(
    fetch: Callable[..., Any], category_id: int
) -> None:
    """Немає ключа `filters` — немає фільтрів. Це відповідь, а не помилка.

    Наївний `metadata["filters"]` тут падав би з `KeyError`, і категорія
    «Оренда та прокат» ламала б форму замість того, щоб показати її без
    додаткових полів.
    """
    assert await fetch("filters-edge-cases", category_id) == ()


async def test_salary_is_a_range_and_its_values_are_not_values(
    fetch: Callable[..., Any],
) -> None:
    """`type: "salary"` — це діапазон, а перелік у ньому описує період.

    Передати туди `monthly` — 400 від OLX. Тому значення й відкидаються: поле
    зі списком «за місяць / за годину» виглядало б як вибір, якого немає.
    """
    filters = by_name(await fetch("filters-edge-cases", JOBS))

    salary = filters["filter_float_salary"]
    assert salary.kind is CategoryFilterKind.RANGE
    assert salary.value_type is CategoryFilterValueType.FLOAT
    assert salary.values == ()

    # Поруч — два `filter_bool_*`, цілий клас фільтрів, який без них загубився б.
    assert filters["filter_bool_accommodation"].kind is CategoryFilterKind.BOOL
    assert filters["filter_bool_management_position"].kind is CategoryFilterKind.BOOL


async def test_small_category_keeps_its_few_filters(fetch: Callable[..., Any]) -> None:
    """Категорія на 608 оголошень (3490 «Автоінструктори») — теж повноцінний опис."""
    filters = by_name(await fetch("filters-edge-cases", 3490))

    assert set(filters) == {
        "filter_float_price",
        "filter_enum_gearbox_type",
        "filter_enum_car_owner",
        "filter_enum_category",
    }
    assert filters["filter_float_price"].suggested_ranges[:2] == (100, 500)


# ──────────────────────── стійкість до змін схеми ────────────────────────


def test_unknown_type_is_skipped_but_not_fatal() -> None:
    """Незнайома пара «тип + префікс» — пропуск із попередженням, а не виняток.

    Малювати поле, не знаючи, як передати його значення, гірше, ніж не
    показати його: користувач заповнить фільтр, який нічого не фільтрує.
    Решта опису при цьому має лишитися робочою.
    """
    payload = olx_response(
        [
            {"name": "filter_enum_colorpicker", "type": "wheel", "label": "Колесо"},
            {"name": "filter_float_total_area", "type": "input", "label": "Площа"},
            {"name": "bogus_name", "type": "select", "label": "Не фільтр"},
        ]
    )

    filters = parse_category_filters(payload, category_id=HOUSES)

    assert [item.name for item in filters] == ["filter_float_total_area"]


def test_missing_metadata_is_loud() -> None:
    """А от зникла `metadata` — це вже зміна схеми, і мовчати про неї не можна.

    Порожній список тут виглядав би як «у категорії немає фільтрів», хоча
    насправді ми перестали їх бачити скрізь.
    """
    with pytest.raises(OlxParseError, match="metadata"):
        parse_category_filters({"data": []}, category_id=HOUSES)


def test_filter_without_label_falls_back_to_its_name() -> None:
    """Фільтр без лейбла лишається робочим: сире ім'я краще за зникле поле."""
    payload = olx_response([{"name": "filter_float_total_area", "type": "input", "label": ""}])

    (area,) = parse_category_filters(payload)

    assert area.label == "filter_float_total_area"


# ───────────────────────── закомічений снімок ─────────────────────────
# Це перевірка самого файла в репозиторії, а не коду: снімок оновлюють
# вручну (`make refresh-dictionaries`), і зіпсувати його редагуванням або
# неповним прогоном скрипта простіше, ніж здається.


@pytest.mark.parametrize("category_id", SNAPSHOT_CATEGORY_IDS)
def test_committed_snapshot_covers_every_declared_category(category_id: int) -> None:
    """Кожна категорія зі списку справді є в снімку й розбирається в модель."""
    snapshot = load_category_filters(category_id)

    assert snapshot is not None, f"категорії {category_id} немає в снімку"
    assert snapshot.items, "категорія в снімку, але без жодного фільтра"
    assert snapshot.generated_at is not None


def test_committed_snapshot_has_the_fields_the_mission_needs() -> None:
    """Нерухомість і авто — заради них снімок і існує (мета місії).

    Площа будинку й рік випуску авто — рівно ті два поля, які розвідка
    перевіряла живими запитами (§4.3.4).
    """
    houses = snapshot_of(HOUSES)
    cars = snapshot_of(CARS)

    area = houses["filter_float_total_area"]
    assert area.kind is CategoryFilterKind.RANGE
    assert area.unit == "м²"

    year = cars["filter_float_motor_year"]
    assert year.kind is CategoryFilterKind.RANGE
    assert year.value_type is CategoryFilterValueType.INTEGER
    assert cars["filter_float_motor_mileage_thou"].unit == "тис.км."

    # Пустишка не має потрапити навіть у снімок: він знімається тим самим
    # клієнтом, тобто вже нормалізованим.
    assert "filter_enum_price" not in houses and "filter_enum_price" not in cars


def test_snapshot_derives_multiple_and_form_provided_from_the_name() -> None:
    """Резерв віддає ті самі прапорці, що й живий OLX, — попри старий JSON.

    Файл снімка знятий до появи `multiple`/`form_provided` і в JSON їх не має,
    тож за замовчуванням обидва були б `False`. Саме тоді, коли OLX лежить,
    форма втратила б мультивибір і намалювала б ціну та стан **удруге** —
    поверх власних полів. Тому обидві ознаки виводяться з `name` у самій
    моделі, а не лише при розборі живої відповіді.
    """
    phones_snapshot = snapshot_of(PHONES)

    assert phones_snapshot["filter_enum_mobile_phone_manufacturer"].multiple is True
    assert phones_snapshot["filter_enum_operating_system"].multiple is True
    # `select` за виглядом, але масив приймає — арність не з `kind` (§3.5.3).
    assert phones_snapshot["filter_enum_state"].multiple is True
    assert phones_snapshot["filter_float_price"].multiple is False

    # Ціна й стан у формі вже є власними полями, тож із динамічної секції їх
    # прибирає саме цей прапорець.
    assert phones_snapshot["filter_float_price"].form_provided is True
    assert phones_snapshot["filter_enum_state"].form_provided is True
    assert phones_snapshot["filter_enum_mobile_phone_manufacturer"].form_provided is False


def test_category_outside_the_snapshot_has_no_fallback() -> None:
    """Категорії поза списком відповідає `None`, а не порожній список.

    Різниця принципова: порожній список означав би «фільтрів немає», і форма
    сховала б поля, які насправді є. `None` чесно каже «резерву немає» — і
    сервіс віддає 503 замість брехні.
    """
    assert 973 not in SNAPSHOT_CATEGORY_IDS
    assert load_category_filters(973) is None
