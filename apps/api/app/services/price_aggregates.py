"""Побудова й прибирання денних цінових агрегатів (`price_aggregates`).

Місія М8, §2 задачі. Модель і обґрунтування форми — у
`app/models/price_aggregate.py`; тут — те, як вона наповнюється.

**Наповнення не залежить від чистки.** Це головна вимога §2, і вона свідомо
вирішена не гачком у життєвому циклі. Прохід агрегації ходить по **живих**
оголошеннях і будує з них зріз за добу; те, що якесь із них колись
заархівують і видалять (`app/services/lifecycle.py`), на вже зібраний рядок не
впливає ніяк — між таблицями немає ні FK, ні каскаду, ні спільного проходу.
Якби агрегат збирався «на виході», з тих рядків, які чистка саме зараз
прибирає, то будь-який пропущений прохід чистки означав би дірку в історії
цін — назавжди, бо джерела вже не буде. Тут пропущений прохід не означає
нічого: наступний перебудує ті самі дні з нуля.

**Ідемпотентність — через `ON CONFLICT DO UPDATE`, а не через «спершу
видалити».** Повторний прогін за ту саму дату переписує лічильники, а не
додає до них, тож числа не подвоюються — скільки б разів прохід не
повторився. Видалення з наступним вставлянням дало б те саме число, але з
вікном, у якому агрегату за цей день не існує, — а читає його бенчмарк, який
про прохід нічого не знає.

⚠️ **Вікно перебудови ширше за добу.** Оголошення потрапляє в базу із
затримкою (фетчер бере все, що свіжіше за `listing_max_age_days`), тож
учорашній день дозбирується ще добу після того, як настав. Тому прохід щоразу
перебудовує останні `price_aggregate_backfill_days` днів, а не лише
сьогоднішній: рядок, зібраний по неповних даних, має шанс стати повним.

⚠️ **Дата зрізу — `published_at`, а не «коли ми побачили».** Питання М8 — про
ринок, а не про наше опитування: ціна належить дню, коли її виставили. Рядки
без `published_at` у зріз не потрапляють — приписати їх сьогоднішньому дню
означало б підняти сьогоднішній кошик за рахунок дня, якого ми не знаємо.

🔴 **Дублікати рахуються один раз.** `duplicate_of_id IS NOT NULL` — це той
самий товар, перевиставлений ще раз (`app/dedup/detector.py`). У розподілі цін
перепост — це та сама ціна, порахована двічі, і саме в тих категоріях, де
перепостять найактивніше, медіана поїхала б найсильніше.

⚠️ **Ключ тонший за категорію.** Крім категорії й гео в ключ входить
`subsegment` — модель авто й дворічний кошик року, прочитані з
`listings.raw->'params'` (`app/services/price_subsegments.py`). До цього ціну
Kia Ceed порівнювали з ціною Kia Sportage: `category_id` для авто — це
**марка**, і моделі всередині неї змішувалися в один сегмент. Категорії, для
яких підсегмент не налаштований, дають `NULL` і поводяться рівно як раніше.

🔴 **Валюти НЕ зводяться між собою — і не зведуться.** `currency` входить у
ключ агрегату, тобто UAH, USD і EUR лежать трьома окремими розподілами.
Рішення свідоме, і ось чому воно саме таке.

Звести їх означало б перерахувати ціни в одну валюту за курсом, а курс — це
курс **на дату**. Агрегат живе рік (`PRICE_AGGREGATE_RETENTION_DAYS`), і за
рік курс змінюється відчутно; при цьому прохід щоразу **перебудовує** останні
`PRICE_AGGREGATE_BACKFILL_DAYS` днів із нуля. Тобто той самий день, зібраний
двічі з різницею в добу, дав би два різні набори кошиків — просто тому, що між
проходами змінився курс. Це прямо ламає ідемпотентність, заради якої тут
стоїть `ON CONFLICT DO UPDATE` і яку стереже окремий тест. Зафіксувати курс на
дату оголошення теж не рятує: його треба звідкись брати, зберігати й лагодити,
коли джерело мовчить, — зовнішня залежність заради фічі, якої ще немає.

⚠️ **Що це означає для споживача (бенчмарк М8).** Відповідати можна лише **в
межах валюти самого оголошення**: медіану для оголошення в USD рахувати за
рядками з `currency = 'USD'`, і ніяк інакше. Складати кошики різних валют в
один розподіл **не можна** — вийде двогорба химера з двох шкал. Сегмент, де
половина оголошень у UAH, а половина в USD, дає дві медіани по половині даних
кожна, і кожна з них правдива у своїй валюті; якщо даних у валюті замало для
висновку, чесна відповідь — «замало даних», а не перерахунок за курсом.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from math import floor, log10
from typing import Any, Final

from sqlalchemy import ColumnElement, Date, Float, case, cast, delete, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import Listing, PriceAggregate
from app.services.price_subsegments import subsegment_expression

logger = logging.getLogger(__name__)

#: Нижня межа першого «справжнього» кошика, у одиницях валюти. Усе, що
#: дешевше, лягає в кошик 0 — окремі межі для копійок нічого не додають, бо
#: питання «дорого чи дешево» на таких числах не стоїть.
BUCKET_MIN: float = 100.0
#: Скільки кошиків на кожне десятикратне зростання ціни. Вісім — це крок
#: приблизно ×1.33, тобто кошик тримає ціну з точністю близько чверті. Для
#: медіани цього досить із запасом (похибка медіани не перевищує ширини
#: кошика, у якому вона лежить), а кошиків на весь діапазон від сотні гривень
#: до десятків мільйонів виходить менше п'ятдесяти — тобто рядків на ключ теж
#: десятки, а не тисячі.
BUCKETS_PER_DECADE: int = 8
#: Стеля номера кошика: усе, що дорожче, лягає в останній. Без неї помилкова
#: ціна з зайвими нулями (а такі в OLX трапляються) розтягнула б розподіл на
#: сотні порожніх кошиків.
BUCKET_MAX_INDEX: int = 47


def _utc_midnight(value: date) -> datetime:
    """Північ цієї дати в UTC — межа для порівняння з `timestamptz`.

    Потрібна лише для надлишкових меж у `build_price_aggregates`: голу `date`
    драйвер порівняв би з `timestamptz`, доклавши часовий пояс сесії, а вся
    суть тих меж — не залежати від нього.
    """
    return datetime.combine(value, time.min, tzinfo=UTC)


def day_expression() -> ColumnElement[date]:
    """Доба публікації **в UTC**, а не в часовому поясі сесії Postgres.

    🔴 Це головна межа всього модуля, і вона тут не з обережності.
    `cast(published_at, Date)` — вираз, який мовчки бере пояс з'єднання: голий
    `timestamptz → date` у Postgres STABLE саме тому, що залежить від
    `TimeZone`. При цьому межі вікна (`today`, `first_day`) рахуються тут-таки
    в Python із `datetime.now(UTC)`. Два пояси, одне вікно — і поки офіційний
    образ `postgres` дефолтиться в UTC, вони випадково збігаються.

    Вимір на живих даних (задача 780, однакове 30-денне вікно, міняли лише
    `SET TIME ZONE` сесії) дав розкид до **+24%** рядків: 8920 в `UTC` проти
    11060 в `Pacific/Kiritimati` і 7892 в `America/Los_Angeles`. Тобто одна
    змінна середовища, зміна образу чи переїзд на керовану БД зсували б межі
    доби — і, що гірше, зсували б їх тихо: числа лишаються правдоподібними.

    Пояс закріплений **у самому виразі**, а не в налаштуваннях движка
    (`connect_args={"server_settings": {"timezone": "UTC"}}`), із трьох причин:

    1. **З'єднання тут не одне.** Крім движка застосунку (`app/core/db.py`) у
       базу ходять своїми з'єднаннями міграції (`alembic/env.py`) і тести
       (`tests/conftest.py`), а ще людина з `psql`. Настройка движка закрила б
       лише перше; вираз істинний у будь-якому з них.
    2. **У дереві вже є прецедент** — `app/services/telemetry.py`, де
       `date_trunc` отримує `"UTC"` третім аргументом рівно з цієї причини.
       Розходитися з ним без потреби не варто.
    3. **`AT TIME ZONE 'UTC'` робить вираз IMMUTABLE**, а не STABLE (immutable
       `timezone(text, timestamptz)` → immutable `date(timestamp)`), тобто
       його, на відміну від голого касту, узагалі можна проіндексувати.

    ⚠️ Настройка движка лишається доречною **на додачу** — як пояс за
    замовчуванням для всього іншого. Вона тут свідомо не замінює вираз:
    закріплення, яке видно в місці, де рахується доба, переживає рефакторинг
    конфіга, а закріплення в конфізі — ні.
    """
    return cast(Listing.published_at.op("AT TIME ZONE")(literal("UTC")), Date)


@dataclass(slots=True)
class PriceAggregateReport:
    """Що зробив прохід: скільки днів перебудовано, скільки рядків і чистка."""

    days: int = 0
    rows: int = 0
    purged: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"days": self.days, "rows": self.rows, "purged": self.purged}


def bucket_index(price: Decimal | float) -> int:
    """Номер цінового кошика для ціни. Логарифмічна шкала, межі назавжди сталі.

    Логарифмічна, а не рівномірна, бо ціни на цьому ринку рознесені на порядки:
    рівномірний крок, придатний для телефонів, дав би одну-єдину сходинку на
    всю нерухомість, а придатний для нерухомості — один кошик на всі телефони.
    Відносна точність кошика однакова в будь-якому місці шкали, і саме це
    потрібно для «на скільки відсотків дешевше за ринок».

    Межі зафіксовані константами й **не залежать від даних**: кошик, зібраний
    торік, означає той самий діапазон, що зібраний сьогодні. Шкала, підігнана
    під наявні ціни (скажімо, перцентилями вибірки), робила б рядки різних днів
    непорівнюваними — а складати їх і є весь сенс форми.
    """
    value = float(price)
    if value < BUCKET_MIN:
        # Сюди ж від'ємні й нульові: у кошик 0, а не помилка. Ціна «0 грн»
        # в OLX означає «договірна», і викидати такі оголошення з лічильника
        # не можна — вони частина ринку.
        return 0

    index = 1 + floor(log10(value / BUCKET_MIN) * BUCKETS_PER_DECADE)
    return min(index, BUCKET_MAX_INDEX)


def bucket_bounds(index: int) -> tuple[float, float | None]:
    """Межі кошика `[low, high)` у одиницях валюти. `None` — «і вище».

    Зворотний бік `bucket_index`: рядок зберігає номер, а читачеві потрібні
    гривні. Тримається поруч навмисно — дві функції, які мусять лишатися
    узгодженими, мають жити в одному місці.
    """
    if index <= 0:
        return 0.0, BUCKET_MIN
    low = BUCKET_MIN * 10 ** ((index - 1) / BUCKETS_PER_DECADE)
    if index >= BUCKET_MAX_INDEX:
        return low, None
    return low, BUCKET_MIN * 10 ** (index / BUCKETS_PER_DECADE)


async def build_price_aggregates(
    session: AsyncSession,
    *,
    days: int | None = None,
    now: datetime | None = None,
) -> int:
    """Перебудувати агрегати за останні `days` днів. Скільки рядків записано.

    Повторний виклик за ті самі дні дає ті самі числа — див. докстрінг модуля.
    """
    window = days if days is not None else settings.price_aggregate_backfill_days
    if window <= 0:
        # Та сама стриманість, що в `archive_removed_listings`: нуль у конфізі
        # не відрізнити від помилки, а «перебудувати нуль днів» — не робота.
        logger.warning("PRICE_AGGREGATE_BACKFILL_DAYS=%s — агрегацію пропущено", window)
        return 0

    today = (now or datetime.now(UTC)).date()
    first_day = today - timedelta(days=window - 1)

    # Пояс закріплений у виразі, а не взятий із з'єднання — див. `day_expression`.
    day_utc = day_expression()
    day = day_utc.label("day")
    # Номер кошика рахує та сама формула, що й `bucket_index`, але в SQL:
    # тягнути мільйони цін у Python заради арифметики немає сенсу. Дві
    # реалізації однієї формули — ціна цього рішення, тож їхній збіг на всій
    # шкалі окремо перевіряє `test_price_aggregates.py`. `case` попереду, а не
    # `greatest` позаду: `log()` від нуля й від'ємного не визначений узагалі.
    bucket = case(
        (Listing.price < BUCKET_MIN, 0),
        else_=func.least(
            1 + func.floor(func.log(cast(Listing.price, Float) / BUCKET_MIN) * BUCKETS_PER_DECADE),
            BUCKET_MAX_INDEX,
        ),
    )

    # Підсегмент усередині категорії (модель авто + дворічний кошик року) —
    # `app/services/price_subsegments.py`. Читається тут, на етапі агрегації,
    # а не на прийомі: `raw->'params'` уже містить усе потрібне
    # (`RAW_KEPT_KEYS`), тож гаряча дорога `services/listings.py` не
    # змінюється, а перебудова старих днів можлива без повторного набору з
    # OLX. Категорія без конфіга дає `NULL` — тобто поведінку до цієї задачі.
    subsegment = subsegment_expression(now).label("subsegment")

    rows = (
        await session.execute(
            select(
                Listing.category_id,
                Listing.region_id,
                Listing.city_id,
                subsegment,
                Listing.currency,
                day,
                bucket.label("bucket"),
                func.count().label("listings"),
            )
            .where(
                Listing.price.is_not(None),
                Listing.currency.is_not(None),
                Listing.published_at.is_not(None),
                day_utc >= first_day,
                day_utc <= today,
                # ⚠️ Надлишкові межі по САМІЙ колонці — підказка планувальнику,
                # а не додатковий фільтр. Два рядки вище фільтрують за виразом
                # `day_expression()`, а індекс у дереві стоїть на сирій колонці
                # (`ix_listings_price_aggregation`, див. `app/models/listing.py`):
                # планувальник бере його лише тоді, коли бачить діапазон по
                # самій колонці — ось він.
                #
                # Запас ±1 доба лишається, хоч після закріплення поясу вираз уже
                # від сесії не залежить: він робить умову свідомо ширшою за ту,
                # що вище, тож набір рядків визначають рівно два рядки з
                # `day_utc`, а ці два не відкидають нічого — перевірено
                # `test_utc_range_hint_does_not_change_rows`.
                Listing.published_at >= _utc_midnight(first_day - timedelta(days=1)),
                Listing.published_at < _utc_midnight(today + timedelta(days=2)),
                # Перепост — це та сама ціна вдруге, див. докстрінг модуля.
                Listing.duplicate_of_id.is_(None),
            )
            .group_by(
                Listing.category_id,
                Listing.region_id,
                Listing.city_id,
                # Групувати треба по самому виразу, а не по його мітці: мітка
                # в `GROUP BY` — розширення Postgres, яке мовчки перестало б
                # працювати, якби вираз колись обгорнули.
                subsegment.element,
                Listing.currency,
                day,
                bucket,
            )
        )
    ).all()

    if not rows:
        return 0

    values = [
        {
            "category_id": row.category_id,
            "region_id": row.region_id,
            "city_id": row.city_id,
            "subsegment": row.subsegment,
            "currency": row.currency,
            "day": row.day,
            "bucket": int(row.bucket),
            "listings": row.listings,
        }
        for row in rows
    ]

    for chunk in _chunks(values):
        statement = insert(PriceAggregate).values(chunk)
        await session.execute(
            statement.on_conflict_do_update(
                constraint="uq_price_aggregates_key",
                # ⚠️ Присвоєння, а не `listings + excluded.listings`: прохід щоразу
                # рахує ключ ЦІЛКОМ, з нуля, тож додавання подвоїло б числа на
                # другому ж проході. Саме тут і живе ідемпотентність.
                set_={"listings": statement.excluded.listings},
            )
        )
    # 🔴 Один `commit` на весь прохід, а не на пачку. Пачки — це межа протоколу
    # (див. `_chunks`), а не одиниця сенсу: день, записаний наполовину, бачив
    # би бенчмарк як день із половиною ринку.
    await session.commit()
    logger.info("Перебудовано цінових агрегатів: %s рядків за %s днів", len(values), window)
    return len(values)


#: Скільки рядків вставляти однією командою.
#:
#: 🔴 Межа не наша, а протоколу: розширений протокол PostgreSQL дозволяє не
#: більше **32767 параметрів** на запит, а рядок агрегату — це вісім колонок,
#: тобто вісім параметрів. 4000 × 8 = 32000, із запасом під зміну складу
#: колонок.
#:
#: ⚠️ Це не оптимізація, а умова працездатності на бойових обсягах. На 37 тис.
#: живих оголошень один `GROUP BY` дає ~35 тис. рядків агрегату — тобто 280
#: тис. параметрів, і одна вставка падала б із `InterfaceError` **ще до** появи
#: `subsegment`. Тонший ключ лише робить цю межу ближчою, бо рядків стає більше.
_INSERT_CHUNK_ROWS: Final = 4000


def _chunks(values: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """Розрізати рядки на пачки, які влазять в один запит."""
    for start in range(0, len(values), _INSERT_CHUNK_ROWS):
        yield values[start : start + _INSERT_CHUNK_ROWS]


async def purge_expired_aggregates(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Видалити агрегати, старші за `price_aggregate_retention_days`.

    Строк явний і кінцевий: агрегат — не персональні дані, але «зберігаємо
    назавжди» лишалося б рішенням, якого ніхто не ухвалював (див. коментар до
    настройки в `app/core/config.py`).
    """
    days = settings.price_aggregate_retention_days
    if days <= 0:
        # Та сама стриманість, що в `purge_poll_runs`: нуль у конфізі не
        # відрізнити від помилки, а ціна помилки тут — стерта історія цін,
        # якої вже нізвідки не взяти.
        logger.warning("PRICE_AGGREGATE_RETENTION_DAYS=%s — прибирання пропущено", days)
        return 0

    cutoff = (now or datetime.now(UTC)).date() - timedelta(days=days)
    # Спершу порахувати, потім видалити — як у `purge_poll_runs`: число
    # потрібне рівно для лога й підсумку, а `rowcount` після `DELETE` у цьому
    # проєкті не використовують ніде.
    stale = select(func.count()).select_from(PriceAggregate).where(PriceAggregate.day < cutoff)
    purged = int(await session.scalar(stale) or 0)
    if not purged:
        return 0

    await session.execute(delete(PriceAggregate).where(PriceAggregate.day < cutoff))
    await session.commit()
    logger.info("Видалено прострочених цінових агрегатів: %s (старші за %s)", purged, cutoff)
    return purged


async def run_price_aggregation(
    session: AsyncSession,
    *,
    days: int | None = None,
    now: datetime | None = None,
) -> PriceAggregateReport:
    """Один прохід: перебудувати свіже вікно, прибрати прострочене."""
    moment = now or datetime.now(UTC)
    window = days if days is not None else settings.price_aggregate_backfill_days
    return PriceAggregateReport(
        days=max(window, 0),
        rows=await build_price_aggregates(session, days=days, now=moment),
        purged=await purge_expired_aggregates(session, now=moment),
    )


def median_from_buckets(counts: dict[int, int]) -> tuple[float, float | None] | None:
    """Межі кошика, у якому лежить медіана. `None` — порожній розподіл.

    Читач агрегату (бенчмарк М8) — окрема робота, але саме ця функція доводить,
    що обрана форма відповідає на питання про типову ціну, тому вона тут, а не
    в майбутньому споживачі. Повертає межі, а не одне число: кошик — це
    діапазон, і вдавати, що медіана відома точніше, було б брехнею про дані.
    """
    total = sum(counts.values())
    if total <= 0:
        return None

    seen = 0
    for index in sorted(counts):
        seen += counts[index]
        if seen * 2 >= total:
            return bucket_bounds(index)
    return None  # pragma: no cover — недосяжно: сума завжди добігає до total
