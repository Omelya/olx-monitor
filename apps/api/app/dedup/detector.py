"""Пошук перепостів: кандидати з індексів, ознаки одним запитом, вердикт правилами.

Три кроки, і кожен окремо дешевий.

**1. Кандидати — тільки з індексів.** Порівнювати оголошення з усією таблицею
не можна навіть на сотнях рядків, а на сотнях тисяч — тим паче. Тому кандидати
беруться трьома вибірками, кожна з яких лягає на свій індекс і має свою стелю:

* точний збіг `phash` (`ix_listing_photos_phash`) — найсильніший вхід;
* trigram-схожість опису (`ix_listings_description_normalized_trgm`);
* той самий продавець (`ix_listings_seller_id`).

Наслідок, з яким ми свідомо живемо: перепост, у якому **і** фото перестиснуті
(хеш зсунувся), **і** опис переписаний, **і** продавець інший, у кандидати не
потрапить. Шукати таке означало б повний перебір; ціна помилки — один зайвий
дубль у стрічці.

**2. Ознаки — одним запитом на всіх кандидатів.** Відстань Гемінга рахує сам
Postgres (`bit_count(a::bit(64) # b::bit(64))`), схожість тексту — `pg_trgm`.
Тягнути фото й описи в Python заради цього немає сенсу.

**3. Вердикт — правилами з `app/dedup/signals.py`.** Тут його немає навмисно:
рішення має читатися й тестуватися без бази.

## 🔴 Що дедуплікація робить із двома джерелами

**Вона працює в межах одного джерела.** Кандидати шукаються тільки серед
оголошень із тим самим `listings.source`, що й у вхідного; оголошення з OLX і
оголошення з AUTO.RIA не порівнюються між собою **ніколи**, навіть якщо це те
саме авто того самого продавця з тими самими фотографіями. Наслідок для
користувача названий прямо: **міжджерельні дублі він побачить** — про одне авто
на двох сайтах прийде два сповіщення.

Це рішення, а не пропуск. Три з восьми ознак у `Signals` — це **непрозорі
ідентифікатори з нумерації OLX**, які між сайтами не означають нічого:

* `seller_id` — `user.id` з API OLX (`app/services/listings.py:378`). Продавець
  на AUTO.RIA має власний id із власного лічильника, і рівність двох таких
  чисел — **збіг, а не той самий продавець**. А `same_seller` — умова в трьох
  правилах із чотирьох (`app/dedup/signals.py`), тобто хибне `True` тут не
  послаблює доказ, а підробляє його. Той самий `seller_id` ще й веде окрему
  вибірку кандидатів (`_by_seller`), тож без звуження вона тягла б у пару
  випадкових чужих оголошень із другого сайта.
* `category_id`, `city_id`/`district_id` — таксономія OLX. `same_category` і
  `same_location` між джерелами так само перетворюються на лотерею.

Лишаються фото й текст, і на них порогів **ніхто не міряв**: `phash`-поріг 6
калібрований на реальних перепостах усередині OLX (перепост дає рівно 0,
найближча пара різних фото — 12), а між сайтами та сама картинка проходить
через два різні конвеєри перестиснення, і скільки бітів вона там втрачає — не
виміряно, бо з AUTO.RIA у базі немає жодного рядка.

**Чому саме в цей бік.** Ціна помилки несиметрична, і про це вся
`app/dedup/signals.py`: зайвий дубль у стрічці — роздратування, схлопнуте
оголошення — **ненадіслане сповіщення**, тобто тиха втрата того, заради чого
користувач прийшов. Пускати на непоміряних порогах ознаки, три з яких свідомо
брешуть, означало б купувати «менше дублів» за «іноді не приходить».

⚠️ **Роадмап §2.5.2, крок 3 формулює це інакше** («саме міжджерельний випадок
і є цінним») — і як опис *цінності* це правда: те саме авто на двох сайтах
справді один товар. Але написано це до того, як хтось подивився, з чого
складаються ознаки. Схлопувати можна буде тоді, коли з'явиться те, чим
міжджерельну пару взагалі можна довести — нормалізований VIN або держномер із
AUTO.RIA, тобто ознака, яка не залежить від нумерації сайта, — і коли на
живій вибірці з обох джерел буде поміряно, скільки бітів `phash` коштує чуже
перестиснення. Ні першого, ні другого сьогодні немає.

**Де це закріплено.** Звуження стоїть у пошуку кандидатів (`_candidate_ids` і
всі три запити під ним), тобто пара з різних джерел не доходить навіть до
підрахунку ознак. Тест — `tests/test_dedup_sources.py`.

**`address_normalized` навмисно НЕ шукається trigram-ом**, тому GIN-індексу за
ним не додано. `map.lat/lon` в OLX розмиті до району (є `radius`), а сама
колонка — це «область, місто, район»: у Києві під неї підпадають десятки тисяч
оголошень, тобто як вхід у пошук кандидатів вона дає шум, а не звуження.
Локацію ми порівнюємо `city_id`/`district_id` для **вже знайдених** кандидатів —
для цього індекс не потрібен.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import Row, Select, distinct, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import BIT
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import settings
from app.dedup.signals import Signals, verdict
from app.models import Listing, ListingPhoto, ListingSource, Notification

logger = logging.getLogger(__name__)

#: Скільки разів максимум переходити по `duplicate_of_id`. Ланцюг завжди має
#: довжину 1 (ми ставимо посилання одразу на корінь групи), але стеля тут — це
#: захист від зациклення, а не оптимізація.
_MAX_CHAIN_DEPTH: Final = 4


@dataclass(frozen=True, slots=True)
class _OwnPhotos:
    """Фотографії оголошення, які годяться в докази."""

    #: Різні хеші (банери магазину вже прибрані) — вхід у всі подальші запити.
    hashes: list[int]
    #: Скільки фотографій їх несуть — знаменник покриття.
    photos: int


@dataclass(frozen=True, slots=True)
class _PhotoSignals:
    """Те, що Postgres порахував про фотографії однієї пари оголошень."""

    matches: int = 0
    distance: int | None = None
    candidate_photos: int = 0


#: «Фотографій не порівнювали» — окремо, щоб не плодити `None`-гілки.
_NO_PHOTOS: Final = _PhotoSignals()


@dataclass(frozen=True, slots=True)
class Candidate:
    """Один розглянутий кандидат разом із причиною рішення."""

    listing_id: int
    signals: Signals
    #: Назва правила, за яким це визнано дублікатом, або `None`.
    rule: str | None
    #: Ключ віку — за ним обирається «оригінал» серед підтверджених.
    age: tuple[datetime, int]


@dataclass(frozen=True, slots=True)
class Match:
    """Підтверджений дублікат: хто, чийого, за яким правилом."""

    listing_id: int
    original_id: int
    rule: str
    signals: Signals


@dataclass(frozen=True, slots=True)
class _Subject:
    """Оголошення, для якого шукаємо оригінал."""

    id: int
    #: Сайт, з якого воно прийшло. Не ознака схожості, а **межа пошуку**:
    #: кандидати беруться тільки з цього ж джерела (див. докстрінг модуля).
    source: ListingSource
    title: str
    description_normalized: str | None
    seller_id: int | None
    price: Decimal | None
    currency: str | None
    city_id: int | None
    district_id: int | None
    category_id: int | None
    published_at: datetime | None
    first_seen_at: datetime
    duplicate_of_id: int | None

    @property
    def age(self) -> tuple[datetime, int]:
        """Чим менший ключ, тим оголошення старіше.

        `published_at` (дата створення в OLX) — головний орієнтир; коли його
        немає, лишається «коли ми його вперше побачили».
        """
        return (self.published_at or self.first_seen_at, self.id)


class DuplicateDetector:
    """Пошук і проставляння `listings.duplicate_of_id`.

    Транзакцією не керує: викликається і з опитування фільтра (де коміт іде
    наприкінці проходу), і з окремої задачі. Хто відкрив — той і закриває.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ──────────────────────────────── пошук ────────────────────────────────

    async def evidence(self, listing_id: int) -> list[Candidate]:
        """Усі розглянуті кандидати з ознаками — включно з відхиленими.

        Потрібне не для роботи, а для калібрування: без відхилених пар
        неможливо побачити, де поріг починає давати хибні спрацювання
        (`scripts/dedup_report.py`).
        """
        subject = await self._load(listing_id)
        if subject is None:
            return []
        own = await self._own_hashes(subject.id)
        candidate_ids = await self._candidate_ids(subject, own.hashes)
        if not candidate_ids:
            return []
        photos = await self._photo_signals(subject.id, own.hashes, candidate_ids)
        rows = await self._session.execute(_attributes(subject, candidate_ids))

        result: list[Candidate] = []
        for row in rows:
            photo = photos.get(row.id, _NO_PHOTOS)
            signals = _signals(subject, row, photo=photo, own_photos=own.photos)
            result.append(
                Candidate(
                    listing_id=row.id,
                    signals=signals,
                    rule=verdict(signals),
                    age=((row.published_at or row.first_seen_at), row.id),
                )
            )
        return result

    async def find(self, listing_id: int) -> Match | None:
        """Найстаріше з підтверджених оголошень — або `None`, якщо сумнівно."""
        confirmed = [
            (item, item.rule) for item in await self.evidence(listing_id) if item.rule is not None
        ]
        if not confirmed:
            return None
        best, rule = min(confirmed, key=lambda pair: pair[0].age)
        return Match(
            listing_id=listing_id,
            original_id=best.listing_id,
            rule=rule,
            signals=best.signals,
        )

    # ──────────────────────────────── запис ────────────────────────────────

    async def resolve(self, listing_id: int) -> Match | None:
        """Знайти оригінал і проставити `duplicate_of_id`."""
        match = await self.find(listing_id)
        if match is None:
            return None
        await self.apply(match)
        return match

    async def resolve_many(self, listing_ids: Sequence[int]) -> list[Match]:
        """Те саме для пачки. Уже позначені оголошення пропускаються."""
        matches: list[Match] = []
        for listing_id in listing_ids:
            subject = await self._load(listing_id)
            if subject is None or subject.duplicate_of_id is not None:
                continue
            match = await self.resolve(listing_id)
            if match is not None:
                matches.append(match)
        return matches

    async def apply(self, match: Match) -> None:
        """Проставити посилання на оригінал.

        Оригіналом вважається **найстаріше** оголошення групи. Зазвичай це
        просто корінь групи кандидата, але буває й навпаки: ми щойно побачили
        оголошення, створене раніше за все, що знали. Тоді перецілюється вся
        група — інакше «оригінал» залежав би від порядку, у якому оголошення
        трапилися нам на очі.
        """
        subject = await self._load(match.listing_id)
        if subject is None:
            return
        root_id = await self._root(match.original_id)
        if root_id is None or root_id == subject.id:
            return
        root = await self._load(root_id)
        if root is None:
            return

        if subject.age < root.age:
            await self._session.execute(
                update(Listing)
                .where(or_(Listing.id == root.id, Listing.duplicate_of_id == root.id))
                .values(duplicate_of_id=subject.id)
            )
            await self._session.execute(
                update(Listing).where(Listing.id == subject.id).values(duplicate_of_id=None)
            )
            logger.info(
                "Оголошення %s виявилося старішим за оригінал %s (правило %s) — "
                "перецілюю групу на нього",
                subject.id,
                root.id,
                match.rule,
            )
            return

        await self._session.execute(
            update(Listing).where(Listing.id == subject.id).values(duplicate_of_id=root.id)
        )
        logger.info(
            "Оголошення %s визнано перепостом %s за правилом «%s» "
            "(фото: збігів=%s, відстань=%s; опис: %.2f; продавець: %s)",
            subject.id,
            root.id,
            match.rule,
            match.signals.photo_matches,
            match.signals.photo_distance,
            match.signals.description_similarity or 0.0,
            match.signals.same_seller,
        )

    # ──────────────────────────── глушіння сповіщень ────────────────────────────

    async def already_notified(self, filter_id: int, listing_ids: Sequence[int]) -> set[int]:
        """Оголошення, про групу яких **цьому фільтру** вже сповіщали.

        П'ятий рубіж новизни поверх чотирьох із `app/services/polling.py`.
        Ключове слово — «цьому фільтру»: інший користувач цього оголошення ще
        не бачив, і глушити його ми не маємо права.

        Джерело тут не згадується й не потрібне: група збирається обходом
        `duplicate_of_id`, а таке посилання може виникнути тільки всередині
        одного джерела (`_candidate_ids`). Тобто глушіння успадковує межу
        пошуку — міжджерельне сповіщення заглушити нічим.
        """
        if not listing_ids:
            return set()
        targets = (
            select(
                Listing.id.label("id"),
                func.coalesce(Listing.duplicate_of_id, Listing.id).label("root"),
            )
            .where(Listing.id.in_(listing_ids))
            .cte("targets")
        )
        group = aliased(Listing)
        statement = (
            select(distinct(targets.c.id))
            .select_from(targets)
            # `id = root OR duplicate_of_id = root` замість `coalesce(...) = root`:
            # перше Postgres бере двома індексами (PK + частковий за
            # `duplicate_of_id`), друге — послідовним читанням таблиці.
            .join(group, or_(group.id == targets.c.root, group.duplicate_of_id == targets.c.root))
            .join(
                Notification,
                (Notification.listing_id == group.id) & (Notification.filter_id == filter_id),
            )
        )
        return set(await self._session.scalars(statement))

    # ──────────────────────────────── деталі ────────────────────────────────

    async def _load(self, listing_id: int) -> _Subject | None:
        row = (
            await self._session.execute(
                select(
                    Listing.id,
                    Listing.source,
                    Listing.title,
                    Listing.description_normalized,
                    Listing.seller_id,
                    Listing.price,
                    Listing.currency,
                    Listing.city_id,
                    Listing.district_id,
                    Listing.category_id,
                    Listing.published_at,
                    Listing.first_seen_at,
                    Listing.duplicate_of_id,
                ).where(Listing.id == listing_id)
            )
        ).one_or_none()
        return None if row is None else _Subject(*row)

    async def _root(self, listing_id: int) -> int | None:
        """Корінь групи дублікатів — з обмеженням на глибину проти зациклення."""
        current = listing_id
        for _ in range(_MAX_CHAIN_DEPTH):
            parent = (
                await self._session.execute(
                    select(Listing.duplicate_of_id).where(Listing.id == current)
                )
            ).one_or_none()
            if parent is None:
                return None
            if parent[0] is None:
                return current
            current = parent[0]
        logger.warning("Ланцюг дублікатів від %s глибший за %s — обриваю", listing_id, current)
        return current

    async def _own_hashes(self, listing_id: int) -> _OwnPhotos:
        """Хеші фото оголошення **за вирахуванням банерів магазину**.

        ⚠️ Найважливіший відсів усього пошуку. Магазини вставляють у кожне своє
        оголошення однакові картинки — банер із гарантією, скан сертифіката,
        фото вітрини. У базі хвилі 2 один такий хеш трапився у 17 оголошеннях
        одного продавця, від «iPhone 15 Pro 128 GB» до «iPhone 16 Pro Max
        256 GB». Без цього відсіву кожен магазин злипався б сам із собою — і в
        кандидати щоразу летіли б два десятки чужих оголошень.

        Разом із хешами повертається кількість **фотографій**, які їх несуть:
        два фото з однаковим хешем — це один доказ, але два рядки, і плутати їх
        у знаменнику покриття не можна.

        Запит дешевий: `IN` по власних хешах (їх одиниці) б'є в
        `ix_listing_photos_phash`.
        """
        mine = (
            select(ListingPhoto.phash)
            .where(ListingPhoto.listing_id == listing_id, ListingPhoto.phash.is_not(None))
            .scalar_subquery()
        )
        rows = await self._session.execute(
            select(
                ListingPhoto.phash,
                func.count(distinct(ListingPhoto.listing_id)).label("listings"),
                func.count().filter(ListingPhoto.listing_id == listing_id).label("photos"),
            )
            .where(ListingPhoto.phash.in_(mine))
            .group_by(ListingPhoto.phash)
        )
        usable = [row for row in rows if row.listings < settings.dedup_common_photo_min_listings]
        return _OwnPhotos(
            hashes=[row.phash for row in usable], photos=sum(row.photos for row in usable)
        )

    async def _candidate_ids(self, subject: _Subject, own_hashes: Sequence[int]) -> list[int]:
        """Кандидати з трьох індексованих вибірок, кожна зі своєю стелею.

        🔴 **Усі три звужені до `subject.source`** — і це єдине місце, де
        рішення «дедуплікація працює в межах одного джерела» перетворюється
        на код. Воно стоїть саме тут, а не в правилах: пара з різних джерел не
        доходить навіть до підрахунку ознак, тож жодне правило не може її
        підтвердити ані сьогодні, ані після зсуву будь-якого порога. Чому
        так — у докстрінгу модуля.
        """
        limit = settings.dedup_max_candidates
        source = subject.source
        found: set[int] = set()
        if own_hashes:
            found |= set(
                await self._session.scalars(_by_photo(subject.id, source, own_hashes, limit))
            )

        if subject.seller_id is not None:
            found |= set(
                await self._session.scalars(
                    _by_seller(subject.id, source, subject.seller_id, limit)
                )
            )

        description = subject.description_normalized
        if description and len(description) >= settings.dedup_min_description_length:
            # ⚠️ Оператор `%` звіряється з `pg_trgm.similarity_threshold`, і саме
            # він дає індексний доступ. Без цього рядка поріг був би глобальним
            # налаштуванням бази, а не нашим; `SET LOCAL` живе до кінця
            # транзакції й нікуди звідси не витікає.
            await self._session.execute(
                text(f"SET LOCAL pg_trgm.similarity_threshold = {_threshold()}")
            )
            found |= set(
                await self._session.scalars(_by_description(subject.id, source, description, limit))
            )

        found.discard(subject.id)
        return sorted(found)

    async def _photo_signals(
        self, listing_id: int, own_hashes: Sequence[int], candidate_ids: Sequence[int]
    ) -> dict[int, _PhotoSignals]:
        """Для кожного кандидата: скільки фото зійшлося, наскільки близько і з якої кількості."""
        if not own_hashes:
            return {}
        rows = await self._session.execute(_photo_distances(listing_id, own_hashes, candidate_ids))
        return {
            row.candidate_id: _PhotoSignals(
                matches=row.matches or 0, distance=row.min_distance, candidate_photos=row.photos
            )
            for row in rows
        }


# ──────────────────────────────── запити ────────────────────────────────


def _threshold() -> str:
    """Поріг trigram-схожості для пошуку кандидатів — рядком для `SET LOCAL`.

    Параметризувати `SET LOCAL` неможливо (Postgres не приймає bind у SET), тож
    значення форматується вручну. Воно приходить із нашого ж конфіга й
    приводиться до float — стороннього вводу тут немає.
    """
    return f"{float(settings.dedup_description_similar):.4f}"


def _by_photo(
    listing_id: int, source: ListingSource, own_hashes: Sequence[int], limit: int
) -> Select[tuple[int]]:
    """Оголошення **того самого джерела**, у яких є фото з таким самим `phash`.

    Точний збіг, а не відстань: він лягає на btree-індекс, а наближені пари
    все одно порахуються потім — але вже на звуженому наборі кандидатів.
    Хеші приходять уже без банерів магазину (`_own_hashes`).

    Єдина з трьох вибірок, якій джерело коштує джойна: `phash` живе в
    `listing_photos`, а `source` — у `listings`. Джойн тут дешевий — по PK на
    вже звужений `ix_listing_photos_phash` набір, — і платити за нього
    доводиться саме тому, що фотографія сама по собі найсильніший вхід:
    прогледіти джерело тут означало б пустити міжджерельну пару далі.
    """
    return (
        select(ListingPhoto.listing_id)
        .distinct()
        .join(Listing, Listing.id == ListingPhoto.listing_id)
        .where(
            ListingPhoto.phash.in_(own_hashes),
            ListingPhoto.listing_id != listing_id,
            Listing.source == source,
        )
        .limit(limit)
    )


def _by_seller(
    listing_id: int, source: ListingSource, seller_id: int, limit: int
) -> Select[tuple[int]]:
    """Свіжі оголошення того самого продавця — найчастіший вид перепосту.

    ⚠️ Звуження джерелом тут не оптимізація, а **виправлення**: `seller_id` —
    це `user.id` із нумерації самого сайта, тож без нього вибірка збирала б
    оголошення чужих людей, у яких на другому сайті випадково той самий номер.
    """
    return (
        select(Listing.id)
        .where(
            Listing.seller_id == seller_id,
            Listing.id != listing_id,
            Listing.source == source,
        )
        .order_by(Listing.id.desc())
        .limit(limit)
    )


def _by_description(
    listing_id: int, source: ListingSource, description: str, limit: int
) -> Select[tuple[int]]:
    """Оголошення того самого джерела зі схожим описом — GIN-індексом `pg_trgm`.

    Порядок предикатів у плані обирає Postgres; `source` тут — це доважок до
    вже індексованого `%`, а не окремий прохід.
    """
    similarity = func.similarity(Listing.description_normalized, description)
    return (
        select(Listing.id)
        .where(
            Listing.id != listing_id,
            Listing.source == source,
            Listing.description_normalized.op("%")(description),
        )
        .order_by(similarity.desc())
        .limit(limit)
    )


def _photo_distances(
    listing_id: int, own_hashes: Sequence[int], candidate_ids: Sequence[int]
) -> Select[Any]:
    """Найменша відстань Гемінга, кількість збігів і розмір набору кандидата.

    `bit_count(a::bit(64) # b::bit(64))` — це XOR двох хешів і підрахунок
    одиниць. Приведення до `bit(64)` обов'язкове: `#` на `bigint` — це зовсім
    інший оператор, а знак `bigint` на побітовому поданні не позначається.

    `photos` (скільки похешованих фото в кандидата) потрібне для покриття: два
    збіги з двох — це той самий товар, два з десяти — пара банерів магазину.
    """
    mine = aliased(ListingPhoto)
    other = aliased(ListingPhoto)
    distance = func.bit_count(
        func.cast(mine.phash, BIT(64)).op("#")(func.cast(other.phash, BIT(64)))
    )
    return (
        select(
            other.listing_id.label("candidate_id"),
            func.min(distance).label("min_distance"),
            func.count(distinct(mine.id))
            .filter(distance <= settings.dedup_phash_max_distance)
            .label("matches"),
            func.count(distinct(other.id)).label("photos"),
        )
        .select_from(mine)
        .join(other, other.listing_id.in_(candidate_ids))
        .where(
            mine.listing_id == listing_id,
            mine.phash.in_(own_hashes),
            other.phash.is_not(None),
        )
        .group_by(other.listing_id)
    )


def _attributes(subject: _Subject, candidate_ids: Sequence[int]) -> Select[Any]:
    """Ознаки кандидатів, які рахує сам Postgres.

    Порожній рядок замість `NULL` в описі — навмисно: `similarity('', x)` дає 0,
    тобто «не схоже», а не `NULL`, який довелося б розбирати окремою гілкою на
    кожному використанні. Довжина при цьому теж 0, і текстова ознака вимикається
    порогом `dedup_min_description_length`.

    `source` у `WHERE` — другий рубіж, а не перший: усі `candidate_ids` уже
    прийшли з вибірок, звужених джерелом (`_candidate_ids`). Умова коштує
    нічого (id вже відомі) і робить інваріант локальним: щоб ознаки
    порахувалися для міжджерельної пари, зламатися має і тут, і там.
    """
    description = subject.description_normalized or ""
    return select(
        Listing.id,
        Listing.seller_id,
        Listing.price,
        Listing.currency,
        Listing.city_id,
        Listing.district_id,
        Listing.category_id,
        Listing.published_at,
        Listing.first_seen_at,
        func.similarity(func.coalesce(Listing.description_normalized, ""), description).label(
            "description_similarity"
        ),
        func.similarity(func.lower(Listing.title), subject.title.lower()).label("title_similarity"),
        func.least(
            func.coalesce(func.length(Listing.description_normalized), 0), literal(len(description))
        ).label("description_length"),
    ).where(Listing.id.in_(candidate_ids), Listing.source == subject.source)


def _signals(subject: _Subject, row: Row[Any], *, photo: _PhotoSignals, own_photos: int) -> Signals:
    """Рядок кандидата → набір ознак, з якого правила зроблять вердикт."""
    return Signals(
        photo_matches=photo.matches,
        # Знаменник покриття — менший із двох наборів: у перепості фотографій
        # часто менше, ніж в оригіналі, і вимагати збігу всіх десяти проти
        # трьох було б несправедливо до самого перепосту.
        photo_total=min(own_photos, photo.candidate_photos) if photo.candidate_photos else 0,
        photo_distance=photo.distance,
        description_similarity=row.description_similarity,
        description_length=row.description_length or 0,
        title_similarity=row.title_similarity,
        same_seller=subject.seller_id is not None and subject.seller_id == row.seller_id,
        same_price=(
            subject.price is not None
            and row.price is not None
            and subject.price == row.price
            and subject.currency == row.currency
        ),
        same_location=(
            subject.city_id is not None
            and subject.city_id == row.city_id
            # Район збігається або невідомий хоча б в одного: OLX проставляє
            # його не всюди, і вимагати його жорстко означало б втратити ознаку.
            and (
                subject.district_id is None
                or row.district_id is None
                or subject.district_id == row.district_id
            )
        ),
        same_category=subject.category_id is not None and subject.category_id == row.category_id,
    )
