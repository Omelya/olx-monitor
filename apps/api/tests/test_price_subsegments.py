"""Підсегмент у ключі цінового агрегату: модель авто й рік із `raw->'params'`.

Місія М8, хвиля 4. Наповнення й ідемпотентність агрегату загалом —
`tests/test_price_aggregates.py`, сторож персональних даних —
`tests/test_price_aggregates_privacy.py`. Тут доводиться рівно одне, але
головне: **дві моделі однієї марки більше не рахуються одним сегментом.**

Чому це взагалі окремий файл. `category_id` для авто — це **марка** (973 BMW,
1037 Kia; 96 прямих дітей 108, `app/olx/taxonomy.py`), тож до цієї задачі ціна
Kia Ceed порівнювалася з ціною Kia Sportage, а VW Golf — з VW Touareg (×2,15
на тому самому році). Тобто «типова ціна марки» була числом, якого на ринку
немає.

⚠️ **Фікстура `_params()` — не декорація, а предмет перевірки.** Вона відтворює
форму, у якій `params[]` реально лежить у `listings.raw`: масив об'єктів
`{key, name, type, value}`, де в `value` — `{key, label}`. Форма звірена з
живими даними (37 037 авто-рядків) і з `docs/olx-api/samples/`. Якщо OLX колись
змінить її, повинні впасти саме ці тести, а не мовчки спорожніти колонка.

🔴 **`motor_year` приходить із `type="input"`, а не `"select"`** — перевірено на
всіх 37 037 рядках, і фікстура це повторює. Тому вираз відбирає параметри **за
формою значення** (`value->>'key'` є), а не за заявленим типом: фільтр по
`type = 'select'` мовчки викинув би рік, тобто половину задачі.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing, PriceAggregate
from app.services.price_aggregates import build_price_aggregates
from app.services.price_subsegments import (
    MOBILE_PHONES_CATEGORY_ID,
    SUBSEGMENTS,
    parameters_for,
)

#: Марка з гілки 108 — саме такий id лежить у живих авто-оголошеннях, і саме
#: на ньому має спрацювати конфіг гілки (сама 108 в оголошенні не буває).
KIA = 1037
BMW = 973
#: Категорія поза будь-яким конфігом: її поведінка не сміє змінитись. 1 —
#: «Нерухомість», корінь власної гілки, до жодного запису в `SUBSEGMENTS` не
#: належить.
UNCONFIGURED_CATEGORY = 1

TODAY = date(2026, 9, 4)
NOW = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)


def _params(**values: str) -> list[dict[str, Any]]:
    """`params[]` рівно тієї форми, у якій його віддає OLX і зберігає `raw`.

    `type` тут `"input"` для року й `"select"` для решти — як у живих даних, а
    не як «мало б бути»: рік приходить саме `input`, і тест на це спирається.
    """
    return [
        {
            "key": key,
            "name": key,
            "type": "input" if key == "motor_year" else "select",
            "value": {"key": value, "label": value.upper()},
        }
        for key, value in values.items()
    ]


async def _seed(
    session: AsyncSession,
    olx_id: int,
    *,
    category_id: int | None = KIA,
    price: float = 25000,
    params: list[dict[str, Any]] | None = None,
    raw: dict[str, Any] | None = None,
) -> Listing:
    """Оголошення з `raw->'params'`: агрегату потрібні лише ціна, ключ і дата."""
    listing = Listing(
        olx_id=olx_id,
        url=f"https://www.olx.ua/d/uk/obyavlenie/test-ID{olx_id}.html",
        title="Оголошення",
        price=Decimal(str(price)),
        currency="UAH",
        category_id=category_id,
        region_id=25,
        city_id=268,
        published_at=datetime.combine(TODAY, time(12, 0), tzinfo=UTC),
        raw=raw if raw is not None else {"id": olx_id, "params": params or []},
    )
    session.add(listing)
    await session.flush()
    return listing


async def _rows(session: AsyncSession) -> list[PriceAggregate]:
    """Усі зібрані рядки агрегату — коли потрібні не лише підсегменти, а й числа."""
    return list((await session.scalars(select(PriceAggregate))).all())


async def _subsegments(session: AsyncSession) -> list[str | None]:
    """Підсегменти всіх зібраних рядків, упорядковані для порівняння."""
    rows = (await session.scalars(select(PriceAggregate))).all()
    return sorted((row.subsegment for row in rows), key=lambda value: (value is None, value or ""))


# ─────────────────────── головне: моделі не змішуються ───────────────────────


async def test_two_models_of_one_brand_are_two_rows(db_session: AsyncSession) -> None:
    """🔴 Суть задачі: Ceed і Sportage однієї марки — це **два** сегменти.

    Той самий день, те саме гео, та сама марка, та сама ціна — усе, що
    відрізняє оголошення, це модель. До цієї задачі вийшов би один рядок із
    лічильником 2, і медіана марки була б спільною для обох.
    """
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2012"))
    await _seed(db_session, 2, params=_params(model="sportage", motor_year="2012"))

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 2, "моделі однієї марки злилися в один сегмент"
    assert await _subsegments(db_session) == [
        "model=ceed;year=2012-2013",
        "model=sportage;year=2012-2013",
    ]


async def test_same_model_and_year_still_land_in_one_row(db_session: AsyncSession) -> None:
    """Зворотний бік: однакова модель і рік — один рядок, лічильник 2.

    Без цього тест вище проходив би й на «кожне оголошення — власний рядок»,
    тобто на агрегаті, який нічого не агрегує.
    """
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2012"))
    await _seed(db_session, 2, params=_params(model="ceed", motor_year="2013"))

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 1
    row = (await db_session.scalars(select(PriceAggregate))).one()
    assert row.subsegment == "model=ceed;year=2012-2013"
    assert row.listings == 2


# ─────────────────────────── кошик року ───────────────────────────


async def test_year_is_bucketed_by_two(db_session: AsyncSession) -> None:
    """2012 і 2013 — один кошик, 2014 — вже інший. Ширина виміряна, не обрана."""
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2012"))
    await _seed(db_session, 2, params=_params(model="ceed", motor_year="2013"))
    await _seed(db_session, 3, params=_params(model="ceed", motor_year="2014"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == [
        "model=ceed;year=2012-2013",
        "model=ceed;year=2014-2015",
    ]


async def test_year_buckets_are_pinned_to_a_constant_not_to_the_data(
    db_session: AsyncSession,
) -> None:
    """Межі кошика рахуються від `YEAR_MIN`, тож не їдуть від складу вибірки.

    Інакше той самий рік потрапляв би в різні кошики залежно від того, які ще
    оголошення трапилися поруч, — і рядки різних днів перестали б складатися.
    """
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="1950"))
    await _seed(db_session, 2, params=_params(model="ceed", motor_year="1951"))
    await _seed(db_session, 3, params=_params(model="ceed", motor_year="2025"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == [
        "model=ceed;year=1950-1951",
        "model=ceed;year=2024-2025",
    ]


# ──────────────────── брудні значення й смітник ────────────────────


async def test_dirty_year_is_dropped_but_the_model_survives(db_session: AsyncSession) -> None:
    """`2044` — друкарська помилка продавця: року немає, модель лишається.

    🔴 Відсутня сходинка не робить `NULL` увесь підсегмент. Модель про ціну
    каже, і викидати це знання через помилку в іншому полі було б втратою
    задарма.
    """
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2044"))
    await _seed(db_session, 2, params=_params(model="ceed", motor_year="1937"))
    await _seed(db_session, 3, params=_params(model="ceed", motor_year="не вказано"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    row = (await db_session.scalars(select(PriceAggregate))).one()
    assert row.subsegment == "model=ceed", "брудний рік не має потрапляти в ключ"
    assert row.listings == 3


async def test_drugie_is_null_and_is_its_own_segment(db_session: AsyncSession) -> None:
    """🔴 «Інша» модель — смітник, а не сегмент: пишеться `NULL`.

    І цей `NULL` — **окремий** сегмент від наявної моделі, а не «ширший зріз,
    куди все зіллється». Та сама дисципліна, що для міста в `_segments()`.
    """
    await _seed(db_session, 1, params=_params(model="drugie", motor_year="2012"))
    await _seed(db_session, 2, params=_params(model="ceed", motor_year="2012"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == ["model=ceed;year=2012-2013", "year=2012-2013"]


async def test_no_params_at_all_is_a_segment_of_its_own(db_session: AsyncSession) -> None:
    """Ні моделі, ні року — `NULL`, і він не зливається з жодною моделлю."""
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2012"))
    await _seed(db_session, 2, params=[])

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == ["model=ceed;year=2012-2013", None]


async def test_missing_raw_does_not_break_the_pass(db_session: AsyncSession) -> None:
    """`raw` без `params` (архівний рядок, друге джерело) — це `NULL`, не падіння.

    `jsonb_array_elements` від не-масиву кидає помилку на рівні всього запиту,
    тож без сторожа один такий рядок валив би весь прохід агрегації.
    """
    await _seed(db_session, 1, raw={})
    await _seed(db_session, 2, raw={"id": 2})
    await _seed(db_session, 3, raw={"id": 3, "params": None})

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 1
    row = (await db_session.scalars(select(PriceAggregate))).one()
    assert row.subsegment is None
    assert row.listings == 3


async def test_params_that_is_not_an_array_does_not_break_the_pass(
    db_session: AsyncSession,
) -> None:
    """🔴 `params` не масивом — це `NULL`, а не впалий прохід.

    `jsonb_array_elements` від об'єкта кидає `cannot extract elements from an
    object`, і помилка ця — рівня **всього запиту**: один такий рядок забрав би
    з собою агрегацію за всі категорії й усі дні, а не лише себе. Тому сторож
    стоїть усередині аргументу функції, а не в `WHERE`, — інакше він тримався б
    на тому, що планувальник обчислить умову раніше (див. `_param_key`).

    Форми взяті не з фантазії: `raw` приходить із чужого API й переживає
    вичищення на архівуванні, тож «щось інше, ніж масив» тут не гіпотеза.
    """
    await _seed(db_session, 1, raw={"params": {"model": "ceed"}})
    await _seed(db_session, 2, raw={"params": "ceed"})
    await _seed(db_session, 3, raw={"params": 7})
    await _seed(db_session, 4, params=_params(model="ceed", motor_year="2012"))

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 2, "не-масив у `params` завалив прохід або з'їв нормальний рядок"
    assert {row.subsegment: row.listings for row in await _rows(db_session)} == {
        "model=ceed;year=2012-2013": 1,
        None: 3,
    }


async def test_separator_in_a_value_is_refused(db_session: AsyncSession) -> None:
    """Значення з `;` або `=` відкидається: інакше воно прикинулось би сходинкою.

    У живих даних таких немає, але ключ формату тримається на роздільниках, і
    покладатися тут на чужий довідник не можна.
    """
    await _seed(db_session, 1, params=_params(model="ce;ed", motor_year="2012"))
    await _seed(db_session, 2, params=_params(model="ce=ed", motor_year="2012"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == ["year=2012-2013"]


# ─────────────────── сумісність: категорія без конфіга ───────────────────


async def test_category_without_a_config_behaves_exactly_as_before(
    db_session: AsyncSession,
) -> None:
    """🔴 Сумісність: категорія поза `SUBSEGMENTS` — один рядок і `NULL`.

    Навіть якщо в `raw->'params'` лежить усе те саме, що і в авто: конфіга на
    цю гілку немає, отже підсегмента немає, отже поведінка байт у байт та, що
    була до задачі.
    """
    await _seed(
        db_session,
        1,
        category_id=UNCONFIGURED_CATEGORY,
        params=_params(model="ceed", motor_year="2012"),
    )
    await _seed(
        db_session,
        2,
        category_id=UNCONFIGURED_CATEGORY,
        params=_params(model="sportage", motor_year="2020"),
    )

    written = await build_price_aggregates(db_session, days=1, now=NOW)

    assert written == 1, "категорія без конфіга почала дробитися на підсегменти"
    row = (await db_session.scalars(select(PriceAggregate))).one()
    assert row.subsegment is None
    assert row.listings == 2


async def test_listing_without_a_category_is_untouched(db_session: AsyncSession) -> None:
    """Оголошення без категорії не належить жодній гілці — `NULL`, і не помилка."""
    await _seed(db_session, 1, category_id=None, params=_params(model="ceed"))

    await build_price_aggregates(db_session, days=1, now=NOW)

    row = (await db_session.scalars(select(PriceAggregate))).one()
    assert row.subsegment is None


async def test_phones_use_their_own_parameter(db_session: AsyncSession) -> None:
    """Правило узагальнене: у телефонів свій параметр, а не «модель авто».

    Саме це відрізняє конфіг від хардкоду авто — і саме цього вимагає мета
    місії «має бути актуально для всіх інших оголошень».
    """
    await _seed(
        db_session,
        1,
        category_id=MOBILE_PHONES_CATEGORY_ID,
        params=_params(mobile_phone_manufacturer="apple", model="ceed"),
    )
    await _seed(
        db_session,
        2,
        category_id=MOBILE_PHONES_CATEGORY_ID,
        params=_params(mobile_phone_manufacturer="samsung", model="ceed"),
    )

    await build_price_aggregates(db_session, days=1, now=NOW)

    assert await _subsegments(db_session) == ["manufacturer=apple", "manufacturer=samsung"]


# ─────────────────────────── ідемпотентність ───────────────────────────


async def test_rerun_keeps_the_same_numbers(db_session: AsyncSession) -> None:
    """Повторний прохід дає ті самі рядки й ті самі числа — у т.ч. для `NULL`.

    🔴 Окремо перевіряється саме рядок із `subsegment IS NULL`: у звичайному
    UNIQUE два `NULL` вважаються різними, тож без `NULLS NOT DISTINCT` такий
    рядок не конфліктував би сам із собою й подвоювався б із кожним проходом.
    """
    await _seed(db_session, 1, params=_params(model="ceed", motor_year="2012"))
    await _seed(db_session, 2, params=[])

    first = await build_price_aggregates(db_session, days=1, now=NOW)
    second = await build_price_aggregates(db_session, days=1, now=NOW)

    assert first == second == 2
    rows = (await db_session.scalars(select(PriceAggregate))).all()
    assert len(rows) == 2, "рядок із NULL-підсегментом подвоївся"
    assert {row.subsegment: row.listings for row in rows} == {
        "model=ceed;year=2012-2013": 1,
        None: 1,
    }


# ──────────────────────────── конфіг ────────────────────────────


def test_brand_of_a_branch_inherits_the_config() -> None:
    """Конфіг заданий на корінь гілки, а працює на марці з оголошення.

    Марок під 108 близько ста, і OLX додає нові; перелічувати їх у конфізі
    означало б правити його щоразу.
    """
    assert parameters_for(KIA) == ("model", "motor_year")
    assert parameters_for(BMW) == ("model", "motor_year")


def test_category_outside_every_branch_has_no_parameters() -> None:
    """Порожній кортеж — штатна відповідь, а не помилка."""
    assert parameters_for(UNCONFIGURED_CATEGORY) == ()
    assert parameters_for(None) == ()


def test_phone_config_is_separate_from_cars() -> None:
    """Телефони мають власний список — конфіг не є «виняток для авто»."""
    assert parameters_for(MOBILE_PHONES_CATEGORY_ID) == ("mobile_phone_manufacturer",)
    assert len(SUBSEGMENTS) >= 2
