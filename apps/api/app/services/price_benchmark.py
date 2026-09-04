"""Бенчмарк ціни: «ця ціна вища / нижча / у межах типової для сегмента».

Місія М8, критерій 5 — **споживач** сховища `price_aggregates`. Саме сховище
наповнюється щогодини (`app/services/price_aggregates.py`), і до цього модуля
його не читав ніхто. Тут — читання: по оголошенню зібрати розподіл цін його
сегмента й сказати, де в цьому розподілі стоїть сама ціна.

Вхід — оголошення, а не фільтр
──────────────────────────────
Питання «ця ціна вища чи нижча за типову» вимагає **самої ціни**, і носій ціни
— оголошення. Фільтр — це запит, а не товар: у нього є діапазон `price_from…
price_to` (або й немає), і порівнювати діапазон із діапазоном означало б
відповідати на інше питання. Оголошення ж приносить одразу все, з чого
складається сегмент: категорію, гео, валюту й ціну — тобто вхід повний за
побудовою, а не зібраний із частин, яких може бракувати.

Видимість оголошення — та сама, що всюди: людина бачить те, що знайшов її
фільтр (`filter_matches`) або за чим вона стежить (`listing_watches`). Нового
поняття власності тут не заводиться, а чуже оголошення нерозрізненне від
неіснуючого — `ListingNotFoundError` (404), як і в решті сервісів.

🔴 Межі кошика доїжджають до відповіді нерозмитими
──────────────────────────────────────────────────
`median_from_buckets()` повертає `tuple[float, float | None]` — межі кошика
`[low, high)`, у якому лежить медіана, де `None` означає «і вище». Це
навмисно: кошик — **діапазон**, і вдавати, що медіана відома точніше, було б
брехнею про дані. Тому назовні йдуть саме дві межі, а не їхня середина, не
округлення й не одне «медіанне число».

Прямий наслідок для вердикту: коли ціна оголошення потрапляє **всередину**
самого медіанного кошика, чесна відповідь — `within` («у межах типової»), а не
вимушений вибір між «вище» й «нижче». Різниця в тому, що `above`/`below`
означають «ціна за межами кошика, у якому лежить медіана» — тобто твердження,
яке дані витримують, — тоді як порівняння з серединою кошика було б
твердженням про точність, якої немає.

🔴 Валюти не зводяться
──────────────────────
Медіана для оголошення в USD рахується **лише** за рядками `currency = 'USD'`.
Складати кошики різних валют в один розподіл не можна: шкала кошиків
логарифмічна й **спільна для всіх валют**, тож USD 1000 і UAH 1000 лягають в
один кошик, будучи різними грошима, — вийшла б двогорба химера з двох шкал.
Перерахунок за курсом теж виключений, і не з ліні: він зробив би агрегат
неідемпотентним (докстрінг `app/services/price_aggregates.py`, §«Валюти НЕ
зводяться»). Замало даних у валюті оголошення → чесне «замало даних», а не
підмішування іншої валюти.

⚠️ Агрегат не фільтрує за статусом оголошення
─────────────────────────────────────────────
`app/services/price_aggregates.py` не імпортує `ListingStatus` узагалі: у зріз
потрапляє все, поки рядок живий, — і `removed`, і `archived`. Тобто розподіл
тут — це **ціни, які виставляли**, а не «ціни, за якими зараз продають».
Спиратися на «це живі оголошення» не можна, і відповідь цього не обіцяє:
питання М8 сформульоване про типову ціну на ринку, а знята з публікації
пропозиція — теж факт про ринок (і, зокрема, продана річ теж мала ціну).
Зворотний бік чесно названий тут, щоб на нього не спиралися хибно.

⚠️ `BenchmarkVerdict` і `SegmentScope` живуть у `app/schemas/price_benchmark.py`
─────────────────────────────────────────────────────────────────────────────
І імпортуються **сюди**, а не навпаки. Напрям єдиний можливий:
`app.schemas.*` не може імпортувати з `app.services.*` на рівні модуля — такий
імпорт тягне `services/__init__.py` → весь пакет → `app.core.errors` →
`app.olx` → назад у `app.schemas`, і цикл падає не в місці імпорту, а при
завантаженні `tests/conftest.py`, з оманливим `ImportError` про частково
ініціалізований модуль. Обидва перелічення — голі `StrEnum` без залежностей,
тож їхнє місце в контракті, а сервіс їх просто вживає.

✅ Часовий пояс вікна — закріплений
──────────────────────────────────
Межі вікна тут рахуються в Python із `datetime.now(UTC)`, а `day` в агрегаті —
виразом `price_aggregates.day_expression()`, який зводить `published_at` до доби
**явно в UTC** (`AT TIME ZONE 'UTC'`), а не в поясі сесії Postgres. Тобто обидва
боки вікна тепер в одному поясі за побудовою, а не завдяки тому, що офіційний
образ `postgres` дефолтиться в UTC.

До закріплення це був борг (§7.9, п. 35): на однакових даних і однаковому
30-денному вікні зміна лише `SET TIME ZONE` сесії давала розкид до +24% рядків.
Стереже `tests/test_session_timezone.py`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.models import Filter, FilterMatch, Listing, ListingWatch, PriceAggregate
from app.schemas.price_benchmark import BenchmarkVerdict, SegmentScope
from app.services.price_aggregates import median_from_buckets

logger = logging.getLogger(__name__)

#: 🔴 Скільки оголошень мусить бути в сегменті, щоб медіана взагалі щось
#: означала. Нижче цього — відповідь «замало даних», а не число.
#:
#: Чому поріг узагалі потрібен. Медіана трьох оголошень — це друге з трьох, і
#: одне випадкове «продам терміново» зсуває її на весь свій кошик. Формально
#: вона рахується й на одному рядку, і саме тому мовчазної межі тут бути не
#: може: відповідь, яка виглядає як бенчмарк і ним не є, гірша за відсутність
#: відповіді — це прямий висновок роадмапу про М8 на малих даних
#: (`docs/roadmap.md`, §7.31, рішення 4).
#:
#: Чому саме 30. Це найменше число, на якому медіана вибірки перестає бути
#: переказом окремих рядків: її похибка спадає як 1/√n, тож на 30 оголошеннях
#: вона вже вужча за один кошик шкали (крок ×1.33, тобто ~25%), а на 10 — ще
#: ні. Верхню межу задає ринок: вимога на кшталт 100 лишила б без відповіді
#: саме вузькі категорії, заради яких сховище й заводили. Число зумисно одне
#: на всі сегменти: поріг, підігнаний під категорію, довелося б обґрунтовувати
#: для кожної окремо.
MIN_SEGMENT_LISTINGS: Final = 30

#: Глибина вікна, за яке збирається розподіл, у днях. Тридцять: місяць — це
#: найкоротший період, у якому вузька категорія набирає `MIN_SEGMENT_LISTINGS`,
#: і водночас достатньо короткий, щоб ціни в ньому ще були «теперішніми» (за
#: рік ринок зсувається помітно, а сховище тримає саме рік —
#: `price_aggregate_retention_days`). Вікно ковзне й закінчується сьогоднішнім
#: днем включно.
BENCHMARK_WINDOW_DAYS: Final = 30


class ListingNotFoundError(NotFoundError):
    """Оголошення немає — або воно не потрапляло цій людині. Випадки нерозрізненні."""

    code = "listing_not_found"
    message = "Оголошення не знайдено"


@dataclass(frozen=True, slots=True)
class SegmentKey:
    """Ключ зрізу в `price_aggregates` — рівно так, як він лежить у таблиці.

    ⚠️ `None` тут означає «рядки, у яких у цій колонці NULL», а **не** «будь-яке
    значення». Це прямо випливає з форми ключа
    (`app/models/price_aggregate.py`): `NULL` у географії — власний ключ. Тому
    зріз «по області» — це не «сума міст цієї області», а окремий рядок, у
    якому `city_id IS NULL`; складати їх самотужки не можна й не потрібно.
    """

    category_id: int | None
    region_id: int | None
    city_id: int | None
    scope: SegmentScope


@dataclass(frozen=True, slots=True)
class PriceBenchmark:
    """Відповідь бенчмарку: вердикт, межі медіанного кошика й на чому це стоїть."""

    verdict: BenchmarkVerdict
    #: Валюта, у якій рахували, — вона ж валюта оголошення. `None` лише коли
    #: ціни (а отже й валюти) в оголошення немає.
    currency: str | None
    #: Ціна самого оголошення — те, що порівнювали.
    price: Decimal | None
    #: 🔴 Нижня межа кошика, у якому лежить медіана. `None` — коли вердикт
    #: `unknown`: меж немає, бо немає й кошика.
    median_low: float | None
    #: 🔴 Верхня межа того самого кошика, **виключна**. `None` означає «і
    #: вище» — останній кошик шкали не має стелі (`bucket_bounds`).
    median_high: float | None
    #: Скільки оголошень стоїть за цією відповіддю.
    listings: int
    #: Який зріз узяли. `None` — коли жоден зі зрізів не набрав даних.
    scope: SegmentScope | None
    #: Скільки днів у вікні — щоб клієнт міг сказати «за місяць», не вгадуючи.
    window_days: int


class PriceBenchmarkService:
    """Читач `price_aggregates`: ціна оголошення проти типової для сегмента."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_listing(self, user_id: int, listing_id: int) -> PriceBenchmark:
        """Бенчмарк для одного оголошення, видимого цій людині.

        Чуже або неіснуюче оголошення — `ListingNotFoundError` (404).
        Оголошення без ціни чи валюти — чесний `unknown`: порівнювати нічого,
        і це не помилка (ціна на OLX буває договірною).
        """
        listing = await self._visible_listing(user_id, listing_id)
        return await self.for_price(
            price=listing.price,
            currency=listing.currency,
            category_id=listing.category_id,
            region_id=listing.region_id,
            city_id=listing.city_id,
        )

    async def for_price(
        self,
        *,
        price: Decimal | None,
        currency: str | None,
        category_id: int | None,
        region_id: int | None,
        city_id: int | None,
        now: datetime | None = None,
    ) -> PriceBenchmark:
        """Те саме, але від голих значень, — щоб не тягти ORM у тест і в майбутнє.

        Виділено окремо навмисно: сюди ж прийде сповіщення «ціна нижча за
        типову», якщо його колись зроблять, і йому оголошення з бази теж не
        потрібне — у нього все це вже є на руках.
        """
        if price is None or currency is None:
            # Не помилка: «договірна» — штатний стан оголошення на OLX.
            return _unknown(price=price, currency=currency)

        today = (now or datetime.now(UTC)).date()
        first_day = today - timedelta(days=BENCHMARK_WINDOW_DAYS - 1)

        for key in _segments(category_id=category_id, region_id=region_id, city_id=city_id):
            counts = await self._bucket_counts(
                key, currency=currency, first_day=first_day, today=today
            )
            total = sum(counts.values())
            if total < MIN_SEGMENT_LISTINGS:
                # Замало — пробуємо ширший зріз. Не «доливаємо» вужчий
                # ширшим: зрізи не складаються, див. `SegmentKey`.
                continue

            bounds = median_from_buckets(counts)
            if bounds is None:  # pragma: no cover — total > 0 гарантує кошик
                continue

            low, high = bounds
            return PriceBenchmark(
                verdict=_verdict(price, low=low, high=high),
                currency=currency,
                price=price,
                median_low=low,
                median_high=high,
                listings=total,
                scope=key.scope,
                window_days=BENCHMARK_WINDOW_DAYS,
            )

        return _unknown(price=price, currency=currency)

    async def _visible_listing(self, user_id: int, listing_id: int) -> Listing:
        """Оголошення, якщо людина його бачить: знайшов фільтр або вона стежить."""
        listing = await self._session.scalar(_visible(user_id, listing_id))
        if listing is None:
            raise ListingNotFoundError
        return listing

    async def _bucket_counts(
        self,
        key: SegmentKey,
        *,
        currency: str,
        first_day: date,
        today: date,
    ) -> dict[int, int]:
        """Розподіл сегмента як `{номер кошика: скільки оголошень}` за вікно.

        Кошики різних днів **складаються за номером** — це і є та властивість
        форми, заради якої зберігають гістограму, а не перцентилі
        (`app/models/price_aggregate.py`). Звичайний `GROUP BY bucket,
        SUM(listings)`, жодного наближення понад ширину кошика.
        """
        rows = (
            await self._session.execute(
                select(PriceAggregate.bucket, func.sum(PriceAggregate.listings).label("listings"))
                .where(
                    *_key_match(key),
                    PriceAggregate.currency == currency,
                    PriceAggregate.day >= first_day,
                    PriceAggregate.day <= today,
                )
                .group_by(PriceAggregate.bucket)
            )
        ).all()
        return {int(row.bucket): int(row.listings) for row in rows}


def _key_match(key: SegmentKey) -> list[ColumnElement[bool]]:
    """Умови на гео-частину ключа: `IS NULL` або `= значення`, і ніколи інакше.

    🔴 **Не `IS NOT DISTINCT FROM`, і це виміряно, а не вгадано.** Читати
    «`NULL` — власний ключ» так і кортить одним оператором, який однаково
    працює з `NULL` і зі значенням, — але для планувальника
    `IS NOT DISTINCT FROM` не є індексованим предикатом, тож він не бере жоден
    складений індекс і замість пошуку по ключу робить прохід по вікну дат.

    Вимір на 5,7 млн рядків (рік × 120 категорій × 25 областей × 2 валюти),
    той самий запит бенчмарку:

    - `IS NOT DISTINCT FROM` → `Parallel Index Scan` по
      `ix_price_aggregates_day`, **179 990 рядків відкинуто фільтром** на
      кожного воркера заради 10 потрібних, **35 мс**;
    - `IS NULL` / `=` → `Index Scan` по `uq_price_aggregates_key`, **0,2 мс**.

    Різниця в 175 разів, і жодного нового індексу для неї не треба: `NULL` чи
    не `NULL` у кожній частині ключа відомо ще на етапі складання запиту, тож
    гілка вибирається тут, у Python, а в SQL їде вже індексований предикат.
    Саме тому міграції ця задача не додає — наявного `uq_price_aggregates_key`
    вистачає, щойно запит перестає ховати від планувальника свій ключ.
    """
    columns = (
        (PriceAggregate.category_id, key.category_id),
        (PriceAggregate.region_id, key.region_id),
        (PriceAggregate.city_id, key.city_id),
    )
    return [column.is_(None) if value is None else column == value for column, value in columns]


def _segments(
    *, category_id: int | None, region_id: int | None, city_id: int | None
) -> list[SegmentKey]:
    """Зрізи від найвужчого до найширшого — у порядку, у якому їх пробують.

    Правило звуження просте: **місто → область → без гео**, і на кожному кроці
    відкидається рівно одна складова, ніколи не додається. Категорія не
    відкидається ніколи: «типова ціна» без категорії — це медіана по всьому
    OLX, тобто число, яке ні з чим не порівнюють.

    ⚠️ Ключ, якого в оголошення немає, у список не потрапляє. Це і є відповідь
    на «а якщо гео бракує»: в оголошення без міста немає зрізу «місто», і
    підставити замість нього область **мовчки** не можна — рядок з
    `city_id IS NULL` це окремий ключ, а не «місто невідоме, візьмемо область».
    Тому в оголошення без міста перший же кандидат — область, і клієнт бачить
    у відповіді `scope: "region"`, тобто знає, що зріз ширший.
    """
    segments: list[SegmentKey] = []
    if city_id is not None:
        segments.append(SegmentKey(category_id, region_id, city_id, SegmentScope.CITY))
    if region_id is not None:
        segments.append(SegmentKey(category_id, region_id, None, SegmentScope.REGION))
    segments.append(SegmentKey(category_id, None, None, SegmentScope.COUNTRY))
    return segments


def _verdict(price: Decimal, *, low: float, high: float | None) -> BenchmarkVerdict:
    """Де ціна відносно медіанного кошика `[low, high)`.

    🔴 Всередині кошика — `within`, а не «трохи вище/нижче за середину». Кошик
    і є та точність, з якою медіана відома; ділити його навпіл означало б
    вигадати знання, якого в даних немає.
    """
    value = float(price)
    if value < low:
        return BenchmarkVerdict.BELOW
    if high is None or value < high:
        # `high is None` — останній кошик шкали, «і вище»: ціна в ньому
        # типова, скільки б вона не була.
        return BenchmarkVerdict.WITHIN
    return BenchmarkVerdict.ABOVE


def _unknown(*, price: Decimal | None, currency: str | None) -> PriceBenchmark:
    """Чесне «не знаю»: без меж, без числа, з нулем оголошень і без зрізу."""
    return PriceBenchmark(
        verdict=BenchmarkVerdict.UNKNOWN,
        currency=currency,
        price=price,
        median_low=None,
        median_high=None,
        listings=0,
        scope=None,
        window_days=BENCHMARK_WINDOW_DAYS,
    )


def _visible(user_id: int, listing_id: int) -> Select[tuple[Listing]]:
    """Оголошення, якщо воно дійшло до цієї людини хоч одним зі шляхів.

    Два шляхи, бо їх рівно два в продукті: фільтр приносить те, що з'явилося
    (`filter_matches`), стеження — те, що сталося з уже знайденим
    (`listing_watches`). `EXISTS`, а не `JOIN`: оголошення, яке знайшли три
    фільтри людини, має лишитися одним рядком, і планувальник на `EXISTS`
    зупиняється на першому ж збігу.
    """
    seen_by_filter = (
        select(FilterMatch.id)
        .join(Filter, Filter.id == FilterMatch.filter_id)
        .where(FilterMatch.listing_id == listing_id, Filter.user_id == user_id)
        .exists()
    )
    watched = (
        select(ListingWatch.id)
        .where(ListingWatch.listing_id == listing_id, ListingWatch.user_id == user_id)
        .exists()
    )
    return select(Listing).where(Listing.id == listing_id, seen_by_filter | watched)


__all__ = [
    "BENCHMARK_WINDOW_DAYS",
    "MIN_SEGMENT_LISTINGS",
    "ListingNotFoundError",
    "PriceBenchmark",
    "PriceBenchmarkService",
    "SegmentKey",
]
