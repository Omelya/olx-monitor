"""Сторож сховища агрегатів: там немає персональних даних. Критерій 2 місії М8.

За зразком `tests/test_listing_raw.py` — того самого сторожа для `listings.raw`.
Форма запозичена свідомо: явний список дозволеного, звірка **набору** з ним в
обидва боки, і перевірка не лише моделі, а й справжньої колонки в базі.

Навіщо він узагалі. Агрегатам дозволено жити рік
(`PRICE_AGGREGATE_RETENTION_DAYS`), тоді як оголошенню з іменем продавця —
два тижні до архіву й ще три місяці до видалення (`app/services/lifecycle.py`,
§12.1 `docs/competitors.md`). Уся ця різниця тримається на одному твердженні:
**агрегат не є персональними даними.** Воно правдиве рівно доти, доки в
таблиці немає нічого, що вказує на людину чи на конкретне оголошення. Одна
колонка `listing_id`, додана колись «щоб можна було подивитись, з чого це
порахувалося», перетворює річне сховище агрегатів на річне сховище оголошень —
і зробить це мовчки.

🔴 **Тест ловить МАЙБУТНЄ додавання поля, а не сьогоднішній стан.** Він не
перевіряє окремий рядок і не шукає заборонених значень — він звіряє **набір
колонок моделі** з `ALLOWED_COLUMNS`. Будь-яка нова колонка — байдуже як
названа й що в ній лежить — не входить у список і валить тест. Тобто
за замовчуванням заборонено все, і дозвіл доводиться дописувати руками, в
окремому рядку діфа, який видно на рев'ю. Список «заборонених імен» працював
би навпаки — пропускав би все, чого автор списку не передбачив, — і саме тому
його тут немає як основного механізму (він є нижче, але як друга сітка, а не
як перша).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing, PriceAggregate
from app.services.price_aggregates import build_price_aggregates

#: 🔴 Усе, що дозволено тримати в агрегаті. Ключ «категорія + гео + дата»,
#: розріз усередині ключа — і числа. Додавати сюди щось нове можна лише разом
#: з відповіддю на питання «чи не вказує це на конкретну людину або на
#: конкретне оголошення».
ALLOWED_COLUMNS: frozenset[str] = frozenset(
    {
        # Сурогатний ключ рядка. Не вказує ні на що поза цією таблицею.
        "id",
        # Категорія — довідник OLX, а не властивість людини.
        "category_id",
        # Гео — категорія МІСЦЕВОСТІ з довідника: область і місто.
        # ⚠️ Ні `latitude`/`longitude`, ні `address*` тут немає й бути не може:
        # округлена координата лишається точкою на карті.
        "region_id",
        "city_id",
        # Підсегмент усередині категорії: модель авто й дворічний кошик року
        # (`model=3-series;year=2012-2013`), виробник телефона. Складає його
        # `app/services/price_subsegments.py`.
        #
        # ❓ «Чи не вказує це на конкретну людину або на конкретне оголошення?»
        # **Ні.** У колонці — нормалізований `key` із **довідника OLX**
        # (`3-series`, `ceed`), тобто значення з фіксованого переліку, який
        # той самий для десятків тисяч оголошень. Це не персональні дані рівно
        # тією мірою, що й `category_id`: і те, і те — категорія товару, а не
        # властивість людини.
        #
        # 🔴 Вирішальне тут не «звучить безпечно», а **звідки береться
        # значення**: виключно `raw->'params'[...].value.key`, ніколи заголовок
        # чи опис. Сирий токен із тексту продавця в цю колонку не потрапляє
        # ніколи — і саме тому парсер заголовків для неї заборонений окремим
        # рішенням, а не на смак. Парсер тягнув би в агрегат підрядки
        # людського тексту, і ось **він** зробив би колонку небезпечною.
        #
        # Роздільність: найвужче можливе значення — «модель + два роки» в межах
        # марки, міста й доби. Це тисячі оголошень на ключ у живих даних, а не
        # одиниці; вказівником на конкретне оголошення воно не стає навіть у
        # найрідшому сегменті, бо в рядку лежить лічильник, а не оголошення.
        "subsegment",
        # Розріз усередині ключа.
        "currency",
        "day",
        "bucket",
        # Єдине число.
        "listings",
    }
)

#: Друга сітка — на випадок, якщо колонку внесуть до списку вище не думаючи.
#: Список саме такий, як його названо в задачі: посилання чи зовнішній id
#: оголошення, id користувача чи фільтра, продавець, телефон, заголовок, URL,
#: довільний текст. Тут це підрядки, а не повні імена: `seller_name`,
#: `olx_seller_id` і просто `seller` мають ловитися однаково.
FORBIDDEN_FRAGMENTS: tuple[str, ...] = (
    "listing",
    "olx",
    "offer",
    "user",
    "filter",
    "seller",
    "phone",
    "contact",
    "email",
    "title",
    "name",
    "url",
    "link",
    "description",
    "text",
    "address",
    "latitude",
    "longitude",
    "lat",
    "lon",
    "geo_point",
    "raw",
)

#: Виняток із сітки вище й **єдиний**: лічильник оголошень. Слово в імені є,
#: людини за ним немає — це кількість, а не оголошення.
FORBIDDEN_EXCEPTIONS: frozenset[str] = frozenset({"listings"})


def _noon(day: date) -> datetime:
    """Полудень UTC названого дня — щоб зріз напевно потрапив саме в цю добу."""
    return datetime.combine(day, time(12, 0), tzinfo=UTC)


def _model_columns() -> set[str]:
    """Імена колонок моделі — те, що бачить SQLAlchemy, а не те, що в докстрінгу."""
    return {column.key for column in inspect(PriceAggregate).columns}


# ───────────────────────── межа перша: модель ─────────────────────────


def test_no_column_outside_the_allowlist() -> None:
    """🔴 Головний сторож: нової колонки в моделі бути не може без рішення.

    Падає на будь-якому полі, доданому в `PriceAggregate` і не внесеному до
    `ALLOWED_COLUMNS` — байдуже, як воно назване. Саме це й потрібно: список
    заборонених імен пропустив би `source_ref` чи `origin`, а цей — ні.
    """
    extra = _model_columns() - ALLOWED_COLUMNS

    assert not extra, (
        f"у `price_aggregates` з'явилися колонки поза списком: {sorted(extra)}. "
        "Якщо це справді не персональні дані й не вказівник на оголошення — "
        "внесіть їх до `ALLOWED_COLUMNS` явно, окремим рядком діфа."
    )


def test_allowlist_does_not_outlive_the_model() -> None:
    """Список не має бути ширшим за модель — інакше він тихо старіє.

    Дозвіл на колонку, якої вже немає, нічого не ламає сьогодні, але завтра
    колонка з таким іменем може повернутися вже з іншим змістом — і пройде
    повз сторожа, бо «вона ж у списку».
    """
    stale = ALLOWED_COLUMNS - _model_columns()

    assert not stale, f"у списку лишились колонки, яких у моделі немає: {sorted(stale)}"


@pytest.mark.parametrize("column", sorted(_model_columns()))
def test_no_column_name_hints_at_a_person_or_a_listing(column: str) -> None:
    """Друга сітка: навіть внесена до списку колонка не може так називатися.

    Ловить випадок, коли колонку додали і **одразу** дописали в
    `ALLOWED_COLUMNS`, не спитавши себе, що в ній лежить. Перший тест на таке
    зелений — і має бути зеленим, бо список саме для цього й існує; цей падає.
    """
    if column in FORBIDDEN_EXCEPTIONS:
        return

    hit = [fragment for fragment in FORBIDDEN_FRAGMENTS if fragment in column]

    assert not hit, (
        f"колонка `{column}` названа як вказівник на людину або на оголошення "
        f"({', '.join(hit)}). В агрегаті мають бути тільки ключ і числа."
    )


def test_no_foreign_key_leaves_the_table() -> None:
    """Жодного FK: ні на `listings`, ні на `users`, ні на `filters`.

    FK перевіряється окремо від імен колонок навмисно. Колонку можна назвати
    `source_id` і провести повз обидві сітки вище, але зовнішній ключ на
    `listings` перетворює рядок на вказівник на конкретне оголошення
    незалежно від того, як його назвали, — а разом із ним і на людину, яка це
    оголошення подала.
    """
    foreign_keys = {
        f"{column.key} -> {target.column.table.name}"
        for column in inspect(PriceAggregate).columns
        for target in column.foreign_keys
    }

    assert not foreign_keys, f"агрегат почав посилатися назовні: {sorted(foreign_keys)}"


# ────────────────────── межа друга: колонка в базі ────────────────────


async def test_stored_table_has_nothing_outside_the_allowlist(db_session: AsyncSession) -> None:
    """Те саме, але по справжній таблиці, а не по моделі.

    Модель і схема — різні речі: колонку можна додати міграцією, не чіпаючи
    моделі взагалі, і тоді сторож на `inspect()` її не побачить. Тут питаємо
    саму базу — ту, яку зібрав `alembic upgrade head` у фікстурі `db_engine`.
    """
    stored = set(
        await db_session.scalars(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'price_aggregates'"
            )
        )
    )

    assert stored, "таблиці `price_aggregates` немає в базі — міграція не накотилась"
    extra = stored - ALLOWED_COLUMNS
    assert not extra, f"у таблиці `price_aggregates` колонки поза списком: {sorted(extra)}"


async def test_aggregate_row_holds_no_trace_of_its_source(db_session: AsyncSession) -> None:
    """Готовий рядок не містить нічого зі свого джерела — ні id, ні тексту.

    Найпряміша перевірка критерію: беремо оголошення з усім, що в ньому є
    персонального, будуємо з нього агрегат і дивимось, чи не осіло щось із
    оголошення в рядку агрегату. Перевірка **за вмістом**, а не за іменами
    колонок, — третій, незалежний від двох попередніх кут зору.
    """
    listing = Listing(
        olx_id=930202706,
        url="https://www.olx.ua/d/uk/obyavlenie/iphone-ID930202706.html",
        title="iPhone 15 Pro у Олександра",
        description="Дзвоніть 0501234567",
        price=25000,
        currency="UAH",
        category_id=85,
        region_id=25,
        city_id=268,
        seller_id=1529422445,
        seller_name="Олександр",
        # 🔴 Доба UTC, а не місцева: вікно агрегації рахується від
        # `datetime.now(UTC).date()` (`app/services/price_aggregates.py`), тож у
        # EEST з півночі до третьої `date.today()` вже завтрашній — оголошення
        # падало б за вікно, і `.one()` кидав би `NoResultFound` щоночі.
        published_at=_noon(datetime.now(UTC).date()),
    )
    db_session.add(listing)
    await db_session.flush()

    await build_price_aggregates(db_session, days=1)

    row = (await db_session.scalars(select(PriceAggregate))).one()
    dumped = " ".join(
        str(getattr(row, column)) for column in sorted(_model_columns()) if column != "id"
    )
    for secret in ("930202706", "Олександр", "1529422445", "iPhone", "0501234567", "olx.ua"):
        assert secret not in dumped, f"{secret!r} просочилося в агрегат"
