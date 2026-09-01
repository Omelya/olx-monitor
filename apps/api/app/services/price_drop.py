"""Подія «ціна впала»: кому про неї писати, від чого рахувати і коли мовчати.

⚠️ **Це той модуль, який читатимуть при першій скарзі на спам** — тому правила
описані тут повністю, а не розкидані по місцях виклику.

**Кому.** Тільки тим фільтрам, які про це оголошення вже сповіщали (є рядок у
`notifications`). Людина, яка ніколи не бачила оголошення, не має отримати
«ціна впала» на товар, про який їй не писали: для неї це повідомлення нізвідки.
Група дублікатів тут навмисно не враховується — вона враховується там, де вже
означає «те саме оголошення», тобто в глушінні перепостів (див. нижче).

**Від чого рахуємо.** Від ціни, **про яку цей фільтр уже сповіщали**, а не від
попереднього зліпка. Різниця видна на найчастішому сценарії спаму: продавець
знижує ціну щодня на два відсотки. Від попереднього зліпка це щодня нова
знижка, тобто сповіщення щодня; від сповіщеної ціни це одна знижка, яка
одного дня набирає поріг, — і одне сповіщення. Після нього відлік починається
від уже надісланої ціни, тож наступне повідомлення прийде тільки після ще
одного справжнього падіння.

«Ціна на момент сповіщення» — це найсвіжіший `listing_snapshots` не пізніше
`notifications.created_at`, тобто рівно те, що показує «було» в історії
(`app/services/notifications.py`). Двох різних визначень «було» в сервісі
немає — і не має з'явитися.

**Скільки.** Поріг подвійний, і спрацьовує **будь-який** із двох:

* `PRICE_DROP_MIN_PERCENT` (5%) ловить дешеві товари, де гривні мало важать:
  200 → 190 це помітно, а 10 ₴ з 30 000 — ні;
* `PRICE_DROP_MIN_AMOUNT` (500 ₴) ловить дорогі, де мало важать відсотки:
  33 500 → 32 000 це всього 4.5%, але півтори тисячі гривень.

Обидва пороги взяті з живих даних хвилі 3, де зафіксовані рівно два справжні
зниження: 800 → 550 (31%, 250 ₴) і 33 500 → 32 000 (4.5%, 1500 ₴). Кон'юнкція
(«і відсотки, і гривні») відсіяла б і те, і те, тому тут диз'юнкція.

**Чиї це пороги.** Числа з конфіга — дефолт сервісу, а не константа: фільтр може
поставити власні (`filters.price_drop_min_percent` і
`filters.price_drop_min_amount`). «Мене цікавлять падіння від 10 %» — це
налаштування, і людина, яка стежить за телевізорами, має право на інший поріг,
ніж людина, яка стежить за велосипедами.

🔴 **`NULL` у колонці — це «як у всіх», а не «нуль».** Порожній поріг означає
дефолт сервісу, і саме тому `worth_sending()` приймає `DropThresholds`, а не
читає `settings` сам: рішення «чи писати» тепер залежить від того, **кому**
пишемо, і мовчазний доступ до глобальних налаштувань зсередини значення втратив
би цю залежність рівно там, де вона з'явилася. Фільтр без власних порогів
поводиться біт у біт як до появи колонок — це перевіряє окремий тест
(`tests/test_price_thresholds.py`).

**Підвищення ціни не сповіщає ніколи.** Воно й так видне в історії, а
повідомлення «стало дорожче» не має адресата.

**Ключ ідемпотентності** — `29500.00→27800.00 UAH`, тобто обидві ціни, а не
лише нова. По-перше, так подія самодостатня: і повідомлення в каналі, і рядок
історії беруть «було» з неї самої, не питаючи базу вдруге. По-друге, для
перепосту «було» лежить на **іншому** оголошенні, і з самої події його не
вивести взагалі. Для захисту від повторів цього достатньо: пара «звідки,
куди» на одне падіння одна, а `UNIQUE (filter_id, listing_id, type,
event_key)` перетворює другу спробу на `DO NOTHING`.

**Перепост, дешевший за надіслане, — теж ця подія.** Дедуплікація глушить
повторні оголошення про той самий товар (п'ятий рубіж новизни в
`app/services/polling.py`), і сама по собі це правильно. Але перевиставляють
товар найчастіше саме заради нової ціни: користувач отримав 29 500, назавтра
той самий телефон висить за 27 800 — і мовчання коштує йому рівно тієї
різниці. Тому дублікат, дешевший за все, про що цьому фільтру вже сповіщали в
цій групі, дає подію «ціна впала». `duplicate_of_id` при цьому проставляється
як завжди: це ставлення до сповіщення, а не до факту дублювання.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import ColumnExpressionArgument, Row, and_, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.selectable import LateralFromClause

from app.core.config import settings
from app.models import Filter, Listing, ListingSnapshot, Notification, NotificationType
from app.services.listings import StoredListing

logger = logging.getLogger(__name__)

#: Роздільник цін у ключі події. Стрілка, а не дефіс: у самій ціні її не буває.
ARROW: Final = "→"

#: Скільки знаків після коми в ключі — стільки ж, скільки в `numeric(14,2)`.
#: Інакше «550» і «550.00» дали б два різні ключі на одне падіння.
_SCALE: Final = Decimal("0.01")
_PERCENT_SCALE: Final = Decimal("0.1")

_EVENT_KEY_RE: Final = re.compile(
    rf"^(?P<was>\d+(?:\.\d+)?){ARROW}(?P<now>\d+(?:\.\d+)?)(?: (?P<currency>[A-Z]{{1,3}}))?$"
)


@dataclass(frozen=True, slots=True)
class DropThresholds:
    """Наскільки має подешевшати оголошення, щоб про це варто було написати.

    Два числа й одне правило («спрацьовує будь-який») — рівно те, що описано в
    докстрінгу модуля. Тип потрібен, щоб пороги їхали в `worth_sending()` одним
    значенням: два `Decimal | None` у сигнатурі рано чи пізно переплутали б
    місцями, а «відсоток» і «гривні» тут різняться лише порядком аргументів.

    ⚠️ **Порожнє значення означає «як у всіх», а не «нуль».** Саме тому розбір
    `NULL → дефолт` живе в одному місці — `resolve()`, — а не повторюється в
    кожного, хто читає колонку фільтра.
    """

    min_percent: Decimal
    min_amount: Decimal

    @classmethod
    def resolve(
        cls, *, min_percent: Decimal | None = None, min_amount: Decimal | None = None
    ) -> DropThresholds:
        """Пороги фільтра, а де їх немає — дефолти сервісу.

        Два порожніх аргументи дають рівно ту пару чисел, що діяла до появи
        пофільтрових порогів, — і це не збіг, а вимога сумісності: фільтр, у
        якому людина нічого не налаштовувала, має сповіщати так само, як
        сповіщав.
        """
        return cls(
            min_percent=(settings.price_drop_min_percent if min_percent is None else min_percent),
            min_amount=(settings.price_drop_min_amount if min_amount is None else min_amount),
        )


@dataclass(frozen=True, slots=True)
class PriceDrop:
    """Падіння ціни: було, стало і наскільки.

    Валюта одна на обидві ціни навмисно: 500 USD замість 500 UAH — це не
    знижка, а зміна валюти, і порівнювати там нічого (див. `between()`).
    """

    was: Decimal
    now: Decimal
    currency: str | None = None

    @property
    def amount(self) -> Decimal:
        """На скільки подешевшало — у валюті оголошення."""
        return self.was - self.now

    @property
    def percent(self) -> Decimal:
        """На скільки подешевшало у відсотках — округлено, це число для людини."""
        return self._ratio.quantize(_PERCENT_SCALE)

    def worth_sending(self, thresholds: DropThresholds) -> bool:
        """Чи варте це падіння повідомлення (правило — у докстрінгу модуля).

        Пороги приходять аргументом, а не читаються з `settings`, і це навмисно:
        відколи їх може задати фільтр, «варте сповіщення» не має відповіді без
        питання «кому». Обов'язковий аргумент (а не `None` за замовчуванням)
        робить неможливим найтихішу з можливих помилок — випадково розіслати
        всім за глобальним порогом, маючи під рукою пофільтровий.
        """
        if self.amount <= 0:
            return False
        return self._ratio >= thresholds.min_percent or self.amount >= thresholds.min_amount

    @property
    def event_key(self) -> str:
        """Ключ ідемпотентності події: `29500.00→27800.00 UAH`."""
        prices = f"{self.was.quantize(_SCALE)}{ARROW}{self.now.quantize(_SCALE)}"
        return f"{prices} {self.currency}" if self.currency else prices

    @property
    def _ratio(self) -> Decimal:
        """Точна частка падіння — саме вона порівнюється з порогом.

        Округлений `percent` для цього не годиться: 4.96% перетворилося б на
        рівно 5.0 і проходило б поріг, якого насправді не досягло.
        """
        if self.was <= 0:
            return Decimal(0)
        return self.amount * 100 / self.was

    @classmethod
    def parse(cls, event_key: str) -> PriceDrop | None:
        """Відновити падіння з ключа події. `None` — ключ не наш або зіпсований.

        М'яко, а не винятком: у таблиці можуть лежати рядки, створені старішим
        кодом або руками, і одне нечитабельне сповіщення не має валити ні
        доставку, ні сторінку історії.
        """
        match = _EVENT_KEY_RE.match(event_key.strip())
        if match is None:
            return None
        try:
            return cls(
                was=Decimal(match["was"]),
                now=Decimal(match["now"]),
                currency=match["currency"],
            )
        except InvalidOperation:  # pragma: no cover — регулярка вже звірила формат
            return None

    @classmethod
    def between(
        cls,
        was: Decimal | None,
        now: Decimal | None,
        *,
        was_currency: str | None,
        currency: str | None,
    ) -> PriceDrop | None:
        """Падіння між двома цінами — або `None`, якщо порівнювати нічого.

        Порівнювати нічого в трьох випадках: ціни немає (вакансії й «віддам
        даром» саме такі), валюта змінилася або ціна не впала.
        """
        if was is None or now is None or was_currency != currency or now >= was:
            return None
        return cls(was=was, now=now, currency=currency)


class PriceDropNotifier:
    """Створення подій «ціна впала» — по одній на фільтр, який їх чекає.

    Транзакцією не керує: викликається і з опитування фільтра, і з трекінгу, а
    там коміт свій. Хто відкрив — той і закриває (як `DuplicateDetector`).
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def announce(self, stored: Sequence[StoredListing]) -> int:
        """Події про все, що подешевшало у щойно записаній пачці.

        Вхід — результат `ListingStore.save_many()`, тобто і видача фільтра, і
        поштучна перевірка трекінгу: подія та сама, звідки ми побачили падіння —
        байдуже. Оголошення, ціна якого не змінилася або зросла, не коштує
        жодного запиту: список фільтрів для нього навіть не питається.
        """
        created = 0
        for item in stored:
            fell = PriceDrop.between(
                item.previous_price,
                item.price,
                was_currency=item.previous_currency,
                currency=item.currency,
            )
            if fell is None:
                continue
            created += len(await self._announce_to_watchers(item))
        return created

    async def announce_cheaper_reposts(
        self, *, filter_id: int, user_id: int, listing_ids: Sequence[int]
    ) -> list[int]:
        """Події про перепости, дешевші за вже надіслане. Повертає id оголошень.

        Виняток із глушіння дублікатів, а не послаблення його: `listing_ids` —
        це саме ті оголошення, які дедуплікація вже визнала повторами
        (`DuplicateDetector.already_notified`), і решта з них лишається
        мовчазною.
        """
        if not listing_ids:
            return []
        drops = await self._cheaper_than_notified(filter_id, listing_ids)
        return await self._insert(
            [
                {
                    "user_id": user_id,
                    "filter_id": filter_id,
                    "listing_id": listing_id,
                    "type": NotificationType.PRICE_DROP,
                    "event_key": drop.event_key,
                }
                for listing_id, drop in drops.items()
            ]
        )

    # ──────────────────────── падіння у відомому оголошенні ────────────────────────

    async def _announce_to_watchers(self, item: StoredListing) -> list[int]:
        """Сповістити тих, кому це оголошення вже надсилали."""
        rows = await self._notified_prices(item.listing_id)
        events: list[dict[str, Any]] = []
        for row in rows:
            drop = PriceDrop.between(
                row.price, item.price, was_currency=row.currency, currency=item.currency
            )
            if drop is None:
                continue
            # Пороги — цього фільтра, а не сервісу: `NULL` у колонках `resolve()`
            # сам переведе в дефолти.
            thresholds = DropThresholds.resolve(
                min_percent=row.price_drop_min_percent, min_amount=row.price_drop_min_amount
            )
            if not drop.worth_sending(thresholds):
                continue
            events.append(
                {
                    "user_id": row.user_id,
                    "filter_id": row.filter_id,
                    "listing_id": item.listing_id,
                    "type": NotificationType.PRICE_DROP,
                    "event_key": drop.event_key,
                }
            )
            logger.info(
                "Оголошення %s подешевшало (%s → %s %s) — сповіщаю фільтр %s",
                item.listing_id,
                drop.was,
                drop.now,
                drop.currency or "",
                row.filter_id,
            )
        return await self._insert(events)

    async def _notified_prices(self, listing_id: int) -> Sequence[Row[Any]]:
        """Кому вже писали про це оголошення — і за яку ціну.

        `DISTINCT ON (filter_id)` — останнє сповіщення кожного фільтра: саме
        від нього рахується знижка, і саме воно робить серію дрібних знижень
        одним повідомленням, а не серією.

        🔴 **`filter_id IS NOT NULL` — обов'язкове.** Про те саме оголошення
        подію може породити і стеження (`notifications.watch_id`), і в такому
        рядку `filter_id` порожній. Без цієї умови сталося б одразу два лиха, і
        обидва мовчки. По-перше, `DISTINCT ON` бере NULL за окреме значення,
        тобто всі події стеження про це оголошення злилися б в одну групу — і
        вона поїхала б у вихід нарівні з фільтрами. По-друге, подія з цієї
        групи створювалася б із `filter_id = NULL` **і** `watch_id = NULL`,
        тобто без джерела взагалі — рівно те, що забороняє
        `CHECK (num_nonnulls(filter_id, watch_id) = 1)`.

        Стеження при цьому нічого не втрачає: власні події про зміну ціни
        (`price_change`) йому робить трекінг, і пороги проти спаму там свої —
        людина обрала конкретне оголошення й хоче знати про будь-яку зміну
        (див. `app/models/listing_watch.py`). Цей модуль лишається про фільтри.

        Ціну до нього дістає той самий `LEFT JOIN LATERAL`, що й історія
        сповіщень: найсвіжіший зліпок не пізніше `created_at`. `LEFT`, а не
        `JOIN`: сповіщення без зліпка до нього — це «ціна невідома», і такий
        фільтр просто не отримає події (порівнювати нема з чим).
        """
        latest = (
            select(
                Notification.filter_id.label("filter_id"),
                Notification.user_id.label("user_id"),
                Notification.created_at.label("created_at"),
            )
            .where(
                Notification.listing_id == listing_id,
                Notification.filter_id.isnot(None),
            )
            .distinct(Notification.filter_id)
            .order_by(
                Notification.filter_id, Notification.created_at.desc(), Notification.id.desc()
            )
            .subquery("latest_notification")
        )
        notified = _price_at(listing_id, latest.c.created_at)
        rows = await self._session.execute(
            select(
                latest.c.filter_id,
                latest.c.user_id,
                notified.c.price,
                notified.c.currency,
                # Пороги їдуть тим самим запитом: інакше на кожен фільтр у
                # видачі був би окремий SELECT, а фільтрів тут стільки ж,
                # скільки людей стежить за цим оголошенням.
                Filter.price_drop_min_percent,
                Filter.price_drop_min_amount,
            )
            .select_from(latest)
            # `join`, а не `outerjoin`: `filter_id` тут уже не NULL (умова
            # вище), а FK гарантує, що рядок фільтра існує.
            .join(Filter, Filter.id == latest.c.filter_id)
            .outerjoin(notified, true())
        )
        return rows.all()

    # ──────────────────────────── дешевший перепост ────────────────────────────

    async def _cheaper_than_notified(
        self, filter_id: int, listing_ids: Sequence[int]
    ) -> dict[int, PriceDrop]:
        """Наскільки кожен перепост дешевший за вже надіслане — якщо дешевший.

        Порівнюємо з **найдешевшим** із того, про що цьому фільтру вже писали в
        цій групі. Не з останнім і не з оригіналом: користувач пам'ятає
        найкращу ціну, яку йому показали, і саме вона має бути планкою — інакше
        після пари перевиставлень поспіль «дешевше» перестало б означати
        «дешевше, ніж я бачив».

        Група збирається так само, як у `DuplicateDetector.already_notified`:
        `id = root OR duplicate_of_id = root` замість `coalesce(...) = root`,
        бо перше Postgres бере двома індексами, а друге — читанням таблиці.
        """
        targets = (
            select(
                Listing.id.label("id"),
                func.coalesce(Listing.duplicate_of_id, Listing.id).label("root"),
                Listing.price.label("price"),
                Listing.currency.label("currency"),
            )
            .where(Listing.id.in_(listing_ids))
            .cte("targets")
        )
        group = aliased(Listing)
        notified = _price_at(Notification.listing_id, Notification.created_at)
        statement = (
            select(
                targets.c.id,
                targets.c.price,
                targets.c.currency,
                func.min(notified.c.price).label("notified_price"),
            )
            .select_from(targets)
            .join(group, or_(group.id == targets.c.root, group.duplicate_of_id == targets.c.root))
            .join(
                Notification,
                and_(Notification.listing_id == group.id, Notification.filter_id == filter_id),
            )
            .join(notified, true())
            # Валюта — частина порівняння: 500 USD проти 500 UAH це не знижка.
            .where(notified.c.currency.is_not_distinct_from(targets.c.currency))
            .group_by(targets.c.id, targets.c.price, targets.c.currency)
        )
        thresholds = await self._thresholds(filter_id)
        drops: dict[int, PriceDrop] = {}
        for row in await self._session.execute(statement):
            drop = PriceDrop.between(
                row.notified_price,
                row.price,
                was_currency=row.currency,
                currency=row.currency,
            )
            if drop is not None and drop.worth_sending(thresholds):
                drops[row.id] = drop
                logger.info(
                    "Оголошення %s — перепост, дешевший за надіслане (%s → %s %s): "
                    "фільтр %s отримає подію, а не мовчання",
                    row.id,
                    drop.was,
                    drop.now,
                    drop.currency or "",
                    filter_id,
                )
        return drops

    async def _thresholds(self, filter_id: int) -> DropThresholds:
        """Пороги одного фільтра — окремим запитом, бо фільтр тут один.

        У `_announce_to_watchers()` фільтрів стільки, скільки людей стежить за
        оголошенням, і пороги там їдуть join-ом. Тут фільтр рівно один на всю
        пачку перепостів, тож join у `GROUP BY`-запит додав би дві колонки й
        нічого не зекономив.

        Фільтра немає — беруться дефолти сервісу. Такого не буває (FK), але
        падати на порожньому рядку заради теоретичної неможливості дорожче, ніж
        повестися як завжди.
        """
        row = (
            await self._session.execute(
                select(Filter.price_drop_min_percent, Filter.price_drop_min_amount).where(
                    Filter.id == filter_id
                )
            )
        ).first()
        if row is None:  # pragma: no cover — FK не дає події без фільтра
            return DropThresholds.resolve()
        return DropThresholds.resolve(
            min_percent=row.price_drop_min_percent, min_amount=row.price_drop_min_amount
        )

    # ──────────────────────────────── запис ────────────────────────────────

    async def _insert(self, events: Sequence[dict[str, Any]]) -> list[int]:
        """Поставити події в чергу (`pending`). Повертає id їхніх оголошень.

        `ON CONFLICT DO NOTHING` на ключі події — штатний захист від повтору:
        те саме падіння, побачене двічі (опитуванням і трекінгом), дає той
        самий `event_key`, тобто один рядок. `IntegrityError` навколо —
        другий рубіж на випадок, коли унікальність спрацює інакше; вставка йде
        в savepoint, тож відкат не забирає з собою решту проходу.
        """
        if not events:
            return []
        statement = (
            pg_insert(Notification)
            .values(list(events))
            # `index_where` обов'язковий: `uq_notifications_event` став
            # **частковим** (`WHERE filter_id IS NOT NULL`), відколи джерелом
            # події може бути стеження, а не лише фільтр. Без повторення умови
            # PostgreSQL не впізнає індекс і падає з «no unique or exclusion
            # constraint matching the ON CONFLICT specification».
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
        except IntegrityError:
            logger.info("Події про це падіння ціни вже створені — другий раз не шлемо")
            return []


def _price_at(
    listing_id: ColumnExpressionArgument[int] | int, moment: ColumnExpressionArgument[datetime]
) -> LateralFromClause:
    """Ціна оголошення на момент сповіщення — рівно один рядок, по індексу.

    Той самий зріз, що показує «було» в історії (`app/services/notifications.py`):
    найсвіжіший зліпок не пізніше мітки сповіщення, пошуком по
    `ix_listing_snapshots_listing_id_captured_at`.

    `captured_at <= moment`, а не `<`: зліпок і сповіщення створюються в одній
    транзакції, а `now()` у Postgres — час її початку, тож мітки збігаються до
    мікросекунди. `id` другим ключем сортування — щоб при збігу міток
    (наприклад, у тесті, де вся історія лежить в одній транзакції) вибір був
    визначеним, а не залежав від плану запиту.
    """
    return (
        select(ListingSnapshot.price.label("price"), ListingSnapshot.currency.label("currency"))
        .where(ListingSnapshot.listing_id == listing_id, ListingSnapshot.captured_at <= moment)
        .order_by(ListingSnapshot.captured_at.desc(), ListingSnapshot.id.desc())
        .limit(1)
        .lateral("price_at_notification")
    )
