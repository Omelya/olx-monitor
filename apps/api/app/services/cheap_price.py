"""Подія «ця ціна нижча за типову для сегмента»: коли про неї писати, а коли мовчати.

⚠️ **Це той модуль, який читатимуть при першій скарзі на спам** — тому правило
описане тут повністю, разом із числом і тим, звідки воно взялося.

Місія М8, критерії 2–3. Споживач того самого сховища, що й `price_benchmark`:
розподіл цін сегмента вже порахований, тут — рішення, чи вартий він того, щоб
розбудити людину. Запиту до `price_aggregates` цей модуль не пише **жодного** —
ходить через `PriceBenchmarkService.for_price()`, і це навмисно (див. «Звідки
беруться межі»).

**Кому.** Фільтру, який щойно знайшов це оголошення. Джерело події —
**фільтр**, не стеження: питання «дешевше за типову» ставиться в момент, коли
оголошення вперше потрапляє людині на очі, і ставить його той самий прохід
воркера, що надсилає `new_listing` (`app/services/polling.py`). Тому ключ
ідемпотентності лягає в `uq_notifications_event` (`filter_id, listing_id, type,
event_key`), а не в `uq_notifications_watch_event`.

🔴 Скільки — і чому саме стільки
────────────────────────────────
У будь-якій вибірці **половина нижча за медіану за визначенням**, тож саме по
собі «дешевше за типову» — не подія, а перепис половини ринку. Мало того:
навіть `verdict == below` (тобто ціна нижча за **нижню межу** медіанного
кошика, а не за медіану) цієї біди не лікує. Вимір на лог-нормальних цінах із
медіаною 25 000 (5000 оголошень × 200 прогонів, три ширини розподілу):

===================  ==========  ==========  ==========
частка оголошень,    σ=0.3       σ=0.5       σ=0.8
що пройшли б поріг   (вузька)    (типова)    (широка)
===================  ==========  ==========  ==========
сам `below`            42.99%      45.80%      47.41%
на 10% нижче           29.88%      37.59%      42.20%
на 20% нижче           17.83%      29.06%      36.56%
**на 25% нижче**       **12.77%**  **24.81%**  **33.58%**
на 40% нижче            3.00%      12.99%      24.11%
===================  ==========  ==========  ==========

Тобто `below` спрацьовує майже на кожному другому оголошенні — це рівно той
шум, якого не можна слати непрошеним.

**Обране число — `CHEAP_MIN_DISCOUNT` = 25%, і воно не вигадане, а взяте зі
шкали самих кошиків.** Крок шкали — `10 ** (1 / BUCKETS_PER_DECADE)`, тобто
×1.33352 на кошик (`app/services/price_aggregates.py`). Опуститися рівно на
**один цілий кошик** нижче за `median_low` означає `1 - 1 / 1.33352 = 0.2501`,
тобто ті самі 25%. Це найменша відстань, яку шкала здатна **розрізнити**: усе,
що ближче, лежить у сусідньому кошику, а сусідній кошик — це в межах похибки,
з якою медіана взагалі відома (докстрінг `median_from_buckets`). Поріг менший
за крок шкали був би твердженням про точність, якої в даних немає, — рівно та
помилка, від якої `_verdict()` уже відмовився, коли не став ділити кошик
навпіл.

Що це дає на обсязі. Фільтр, у який щодня падає ~20 нових оголошень, отримав би
за самим `below` 8–9 сповіщень щодня — тобто половину своєї видачі вдруге, під
іншим заголовком. З порогом 25% це 2.5 (вузька категорія), 4.9 (типова) і 6.7
(широка) на день, причому у вузькій категорії — там, де «типова ціна» взагалі
щось означає, — падіння шестикратне. Ширші розподіли відсіюються гірше, і це
чесний наслідок того, що в них «типової ціни» просто менше: коли ціни
розкидані на порядок, дешевше за медіану на чверть — це справді звичайна річ.

Поріг **один на всі сегменти й не налаштовується**: це константа сервісу, а не
колонка. Число виведене зі шкали кошиків, а шкала одна на весь сервіс, тож
пофільтровий поріг не мав би з чого братися. Налаштовуваність — окрема задача,
якщо дефолт комусь не підійде; на відміну від `price_drop`, де пороги
з'явилися з живої потреби («цікавлять падіння від 10%»), тут такої потреби ще
ніхто не висловив.

🔴 Коли мовчимо — і це важливіше за те, коли пишемо
───────────────────────────────────────────────────
* **Сегмент не набрав `MIN_SEGMENT_LISTINGS` (30).** Це `verdict == unknown`, і
  воно означає «не знаю», а не «дешево». Перетворити «замало даних» на
  сповіщення означало б будити людину числом, яке сам сервіс не готовий
  показати в ендпоінті, — і саме на такому сповіщенні вона щось побудує.
* **`price is None` — договірна ціна.** Порівнювати нема чого, події немає.
  Штатний стан оголошення на OLX, не помилка.
* **`verdict` будь-який, крім `below`.** `within` — ціна типова, `above` — вища.
* **Ціна нижча за `median_low`, але менш ніж на 25%** — див. таблицю вище.

🔴 Чесність відповіді зберігається, а не пом'якшується (§7.32)
──────────────────────────────────────────────────────────────
Подія несе в `event_key` рівно те, що знає бенчмарк, і нічого понад те:

* **межі кошика їдуть нерозмитими** — `median_low` і `median_high` окремо.
  Ніякої середини `(low+high)/2`, ніякого «≈ 27 000»: кошик — це та точність, з
  якою медіана відома, і одне число на його місці було б вигадкою;
* **`median_high is None` означає «і вище»**, а не «даних немає»: останній
  кошик шкали не має стелі. У ключі це порожня права межа;
* **валюта — оголошення, і вона в ключі є.** Розподіл рахувався лише за
  рядками цієї валюти, без перерахунку за курсом;
* **`scope` у ключі теж є, і його видно в тексті.** «Дешевше за типову в Києві»
  й «дешевше за типову по Україні» — твердження різної ваги, і надрукувати їх
  однаково означало б ввести в оману.

**Ключ ідемпотентності** — `below 18000.00<23713.74..31622.78 UAH city`, тобто
вердикт, ціна оголошення, обидві межі кошика, валюта і зріз. Питання, на яке
він відповідає: *скільки разів про одне оголошення в одному фільтрі варто
написати «дешевше за типову»?* Відповідь — **щоразу, коли змінилося саме
твердження**, і не частіше. Ціна оголошення може впасти ще раз (тоді це нове,
сильніше твердження), межі кошика пливуть із часом, а зріз може розширитися з
міста на область, коли даних у місті не стане. Кожне з цих чисел у ключі, тому
повторний прохід воркера на **незмінних** даних дає той самий ключ і
`ON CONFLICT DO NOTHING`, а справді нове твердження — новий рядок.

Порожній ключ (як у `new_listing`) тут не годиться: він згорнув би подію до
«одна на оголошення назавжди» й замовчав би те, заради чого її й заводили, —
оголошення, яке подешевшало ще на чверть. Самої лише ціни теж мало: та сама
ціна проти іншого кошика — це інше твердження, і саме воно поїде в текст.

**Звідки беруться межі.** Тільки з `PriceBenchmarkService.for_price()` — свого
запиту до `price_aggregates` тут немає й не має з'явитися. Причина виміряна:
гео-частина ключа агрегатів містить `NULL`-и, і спокуса накрити їх одним
`IS NOT DISTINCT FROM` коштує **175× швидкодії** (35 мс проти 0.2 мс на 5.7 млн
рядків), бо для планувальника це не індексований предикат. Гілка `IS NULL` / `=`
обирається в Python, і робить це `_key_match()` у `price_benchmark` — один раз
на весь сервіс.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import Row, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Listing, Notification, NotificationType
from app.schemas.price_benchmark import BenchmarkVerdict, SegmentScope
from app.services.listings import StoredListing
from app.services.price_benchmark import PriceBenchmark, PriceBenchmarkService

logger = logging.getLogger(__name__)

#: 🔴 Наскільки нижче за `median_low` має стояти ціна, щоб про неї варто було
#: написати. Виведено зі шкали кошиків, а не обрано на око: крок шкали —
#: `10 ** (1 / BUCKETS_PER_DECADE)` = ×1.33352, тож рівно один цілий кошик
#: нижче — це `1 - 1 / 1.33352` = 0.2501. Менша відстань лежить у сусідньому
#: кошику, тобто в межах похибки самої медіани. Повне обґрунтування з виміром —
#: у докстрінгу модуля, розділ «Скільки».
CHEAP_MIN_DISCOUNT: Final = Decimal("0.25")

#: Роздільник меж кошика в ключі події. Дві крапки, бо це діапазон, а не одне
#: число, — і в самій ціні їх не буває.
RANGE: Final = ".."

#: Порожня верхня межа в ключі: останній кошик шкали не має стелі, і «і вище»
#: пишеться саме відсутністю числа, а не нулем чи великим числом.
_NO_CEILING: Final = ""

#: Стільки ж знаків після коми, скільки в `numeric(14,2)`: інакше «18000» і
#: «18000.00» дали б два різні ключі на одне твердження.
_SCALE: Final = Decimal("0.01")

#: Межі кошика — числа з плаваючою комою (`bucket_bounds`), і в ключі вони
#: мусять округлюватися однаково від прогону до прогону, інакше найменша
#: різниця в останньому знаку зробила б дубль.
_BOUND_SCALE: Final = Decimal("0.01")

_AMOUNT: Final = r"\d+(?:\.\d+)?"
_EVENT_KEY_RE: Final = re.compile(
    rf"^(?P<verdict>below) (?P<price>{_AMOUNT})"
    rf"<(?P<low>{_AMOUNT}){re.escape(RANGE)}(?P<high>{_AMOUNT})?"
    rf" (?P<currency>[A-Z]{{1,3}}) (?P<scope>city|region|country)$"
)


@dataclass(frozen=True, slots=True)
class CheapPrice:
    """Твердження «ця ціна нижча за типову для сегмента» — з усім, на чому воно стоїть.

    🔴 **Межі кошика лежать тут нерозмитими, і зводити їх в одне число не
    можна.** `median_low` і `median_high` — це та точність, з якою медіана
    відома (`median_from_buckets`), а `(low + high) / 2` було б твердженням про
    точність, якої немає. Канал друкує обидві межі; що з ними робити далі —
    питання розмітки, а не фактів.

    `median_high is None` означає **«і вище»**, а не «даних немає»: останній
    кошик шкали не має стелі. Ці два стани переплутати найлегше, тому вони
    названі тут, а не лише в докстрінгу модуля.
    """

    #: Ціна оголошення — те, що порівнювали.
    price: Decimal
    #: Нижня межа кошика, у якому лежить медіана сегмента.
    median_low: Decimal
    #: Верхня межа того самого кошика, **виключна**. `None` — «і вище».
    median_high: Decimal | None
    #: Валюта оголошення, вона ж валюта розподілу: валюти не зводяться.
    currency: str
    #: Наскільки широкий зріз довелося взяти. Різні за вагою твердження, і
    #: людина має бачити, яке саме їй надіслали.
    scope: SegmentScope

    @property
    def discount(self) -> Decimal:
        """Наскільки ціна нижча за нижню межу кошика — часткою від межі.

        Саме ця величина порівнюється з порогом, і вона ж перетворюється на
        відсотки для людини. Від `median_low`, а не від середини кошика: середини
        в кошика немає (див. докстрінг класу).
        """
        if self.median_low <= 0:  # pragma: no cover — кошик 0 має межу 100
            return Decimal(0)
        return (self.median_low - self.price) / self.median_low

    @property
    def percent(self) -> Decimal:
        """На скільки відсотків дешевше — округлено, це число для людини.

        ⚠️ Порівнювати з порогом треба `discount`, а не це: 24.96% округлилося б
        до рівних 25.0 і проходило б поріг, якого насправді не досягло. Та сама
        пастка, що в `PriceDrop.percent`, і те саме рішення.
        """
        return (self.discount * 100).quantize(Decimal("0.1"))

    def worth_sending(self) -> bool:
        """Чи варте це твердження повідомлення (правило — у докстрінгу модуля).

        Порогу в аргументах немає навмисно — на відміну від `PriceDrop`, тут
        він один на весь сервіс і виведений зі шкали кошиків, а не з чиїхось
        уподобань. Якщо колись з'явиться пофільтровий поріг, аргумент додасться
        разом із колонкою, а не раніше.
        """
        return self.discount >= CHEAP_MIN_DISCOUNT

    @property
    def event_key(self) -> str:
        """Ключ ідемпотентності: `below 18000.00<23713.74..31622.78 UAH city`.

        Усе, з чого складається твердження: вердикт, ціна, обидві межі кошика,
        валюта і зріз. Змінилося будь-що з цього — це інше твердження, і воно
        варте окремого рядка; не змінилося нічого — `ON CONFLICT DO NOTHING`.
        Чому саме так — у докстрінгу модуля, розділ про ключ.
        """
        high = _NO_CEILING if self.median_high is None else str(self.median_high.quantize(_SCALE))
        bounds = f"{self.median_low.quantize(_SCALE)}{RANGE}{high}"
        return (
            f"{BenchmarkVerdict.BELOW.value} {self.price.quantize(_SCALE)}<{bounds} "
            f"{self.currency} {self.scope.value}"
        )

    @classmethod
    def parse(cls, event_key: str) -> CheapPrice | None:
        """Відновити твердження з ключа події. `None` — ключ не наш або зіпсований.

        М'яко, а не винятком: у таблиці можуть лежати рядки, створені старішим
        кодом або руками, і одне нечитабельне сповіщення не має валити ні
        доставку, ні сторінку історії. Те саме рішення, що в `PriceDrop.parse()`.
        """
        match = _EVENT_KEY_RE.match(event_key.strip())
        if match is None:
            return None
        try:
            return cls(
                price=Decimal(match["price"]),
                median_low=Decimal(match["low"]),
                median_high=Decimal(match["high"]) if match["high"] else None,
                currency=match["currency"],
                scope=SegmentScope(match["scope"]),
            )
        except (InvalidOperation, ValueError):  # pragma: no cover — регулярка вже звірила
            return None

    @classmethod
    def from_benchmark(cls, benchmark: PriceBenchmark) -> CheapPrice | None:
        """Твердження з відповіді бенчмарку — або `None`, якщо його немає.

        🔴 `None` тут — це і є «мовчимо», і причин у нього три, усі рівноцінні:
        вердикт не `below` (ціна типова або вища), сегмент не набрав
        `MIN_SEGMENT_LISTINGS` (тоді вердикт `unknown` — «не знаю», і воно **не
        перетворюється на «дешево»**), або ціни в оголошення немає взагалі
        (договірна). Поріг тут ще не перевіряється: `from_benchmark()` відповідає
        на «чи є про що казати», `worth_sending()` — на «чи варто про це будити».
        """
        if benchmark.verdict is not BenchmarkVerdict.BELOW:
            return None
        # `below` без цих трьох не буває: вердикт рахується тільки тоді, коли
        # сегмент набрав даних, а ціна й валюта на місці. Перевірка тут —
        # ціна вужчих типів у полях, а не недовіра до бенчмарку.
        if benchmark.price is None or benchmark.currency is None:  # pragma: no cover
            return None
        if benchmark.median_low is None or benchmark.scope is None:  # pragma: no cover
            return None
        return cls(
            price=benchmark.price,
            median_low=Decimal(str(benchmark.median_low)).quantize(_BOUND_SCALE),
            median_high=(
                None
                if benchmark.median_high is None
                else Decimal(str(benchmark.median_high)).quantize(_BOUND_SCALE)
            ),
            currency=benchmark.currency,
            scope=benchmark.scope,
        )


class CheapPriceNotifier:
    """Створення подій «ціна нижча за типову» — по одній на фільтр, який знайшов оголошення.

    Транзакцією не керує: викликається з опитування фільтра, а там коміт свій.
    Хто відкрив — той і закриває (як `PriceDropNotifier` і `DuplicateDetector`).
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._benchmark = PriceBenchmarkService(session)

    async def announce(
        self, *, filter_id: int, user_id: int, stored: Sequence[StoredListing]
    ) -> list[int]:
        """Події про все, що виявилося помітно дешевшим за типове. Id оголошень.

        Вхід — те, що цей фільтр щойно визнав новим для себе (і про що вже пішов
        `new_listing`). Порядок саме такий навмисно: «дешевше за типову» — це
        друге твердження про те саме оголошення, а не заміна першому. Людина,
        якій оголошення не надсилали, не має отримати про нього довідку про
        ринок — для неї це повідомлення нізвідки (те саме правило, що в
        `app/services/price_drop.py`).

        Оголошення без ціни жодного запиту не коштує: сегмент для нього навіть
        не питається (`price is None` — договірна, порівнювати нема чого).
        """
        priced = [item.listing_id for item in stored if item.price is not None]
        if not priced:
            return []

        events: list[dict[str, Any]] = []
        for row in await self._segments(priced):
            cheap = await self._cheap_price(row)
            if cheap is None:
                continue
            events.append(
                {
                    "user_id": user_id,
                    "filter_id": filter_id,
                    "listing_id": row.id,
                    "type": NotificationType.CHEAP_PRICE,
                    "event_key": cheap.event_key,
                }
            )
            logger.info(
                "Оголошення %s дешевше за типову для сегмента на %s%% "
                "(%s проти %s%s %s, зріз %s) — сповіщаю фільтр %s",
                row.id,
                cheap.percent,
                cheap.price,
                cheap.median_low,
                "" if cheap.median_high is None else f"{RANGE}{cheap.median_high}",
                cheap.currency,
                cheap.scope.value,
                filter_id,
            )
        return await self._insert(events)

    async def _segments(self, listing_ids: Sequence[int]) -> Sequence[Row[Any]]:
        """Ціна, валюта й гео пачки оголошень — одним запитом на прохід.

        ⚠️ Гео в `StoredListing` немає, і додавати його туди заради цього
        сервісу не варто: `ListingStore` відповідає за запис, а не за те, що з
        оголошенням робитимуть далі, і кожне нове поле там довелося б заповнювати
        всім його читачам. Тут же потрібен рівно один запит на прохід воркера, а
        не на оголошення, — а `listing_id` пачки вже на руках.

        Ціна береться теж звідси, а не з `StoredListing`: обидва джерела дають те
        саме число (запис уже стався в цій транзакції), і брати обидві половини
        порівняння з одного рядка надійніше, ніж зшивати їх із двох місць.
        """
        return (
            await self._session.execute(
                select(
                    Listing.id,
                    Listing.price,
                    Listing.currency,
                    Listing.category_id,
                    Listing.region_id,
                    Listing.city_id,
                ).where(Listing.id.in_(listing_ids))
            )
        ).all()

    async def _cheap_price(self, row: Row[Any]) -> CheapPrice | None:
        """Твердження про одне оголошення — або `None`, якщо його немає.

        Два «мовчимо» тут поруч навмисно: бенчмарк не сказав `below` (типова,
        вища або «не знаю») і бенчмарк сказав `below`, але поріг не набрано.
        Причини різні, наслідок один, і плутати їх не можна — саме тому вони
        рознесені по двох викликах, а не злиті в одну умову.
        """
        benchmark = await self._benchmark.for_price(
            price=row.price,
            currency=row.currency,
            category_id=row.category_id,
            region_id=row.region_id,
            city_id=row.city_id,
        )
        cheap = CheapPrice.from_benchmark(benchmark)
        if cheap is None or not cheap.worth_sending():
            return None
        return cheap

    async def _insert(self, events: Sequence[dict[str, Any]]) -> list[int]:
        """Поставити події в чергу (`pending`). Повертає id їхніх оголошень.

        Дослівно те саме рішення, що в `PriceDropNotifier._insert()`, і
        навмисно те саме: `ON CONFLICT DO NOTHING` на ключі події — штатний
        захист від повтору, а `IntegrityError` навколо — другий рубіж.

        `index_where` обов'язковий: `uq_notifications_event` частковий
        (`WHERE filter_id IS NOT NULL`), і без повторення умови PostgreSQL не
        впізнає індекс. Вставка йде в savepoint, тож відкат не забирає з собою
        решту проходу.

        🔴 Рядок не видаляється навіть після провалу доставки — інакше ретрай
        перетворився б на спам (`app/models/notification.py`).
        """
        if not events:
            return []
        statement = (
            pg_insert(Notification)
            .values(list(events))
            .on_conflict_do_nothing(
                index_elements=[
                    Notification.filter_id,
                    Notification.listing_id,
                    Notification.type,
                    Notification.event_key,
                ],
                index_where=Notification.filter_id.isnot(None),
            )
            .returning(Notification.listing_id)
        )
        try:
            async with self._session.begin_nested():
                return list(await self._session.scalars(statement))
        except IntegrityError:  # pragma: no cover — другий рубіж поверх DO NOTHING
            logger.info("Події про цю ціну вже створені — другий раз не шлемо")
            return []
