"""Запис оголошень OLX у базу: `listings`, `listing_photos`, `listing_snapshots`.

Модуль нічого не знає ні про фільтри, ні про сповіщення — це рівень «зберегти
те, що побачили». Хто саме побачив, вирішують `app/services/polling.py`
(оголошення з видачі фільтра) і `app/services/tracking.py` (поштучна перевірка
стану вже відомих).

Три рішення, які варто пояснити.

**Upsert за ключем `(source, olx_id)`, а не «спочатку SELECT, потім INSERT
або UPDATE».** `listings` глобальні: те саме оголошення одночасно бачать
фільтри різних користувачів, і два воркери легко зайдуть сюди з одним id.
`INSERT ... ON CONFLICT (source, olx_id) DO UPDATE` робить це атомарним;
`first_seen_at` у списку оновлюваних колонок навмисно немає — «коли ми
побачили його вперше» не переписується ніколи.

⚠️ **Ключ складений, бо число id саме по собі оголошення не визначає.**
Лічильники OLX і AUTO.RIA незалежні, тож той самий `olx_id` у двох джерелах —
це два різні оголошення (міграція `f9a2c47b8e13`, роадмап §2.5.2). Джерело
екземпляр знає одне — те, з яким його створили, — і в жоден запит воно не
приходить ззовні.

**Попередній стан читається одним запитом на всю пачку.** Він потрібен лише
щоб вирішити, чи писати зліпок в історію: порівнювати треба з тим, що було
**до** upsert-а. Гонка тут можлива (двоє вставляють одночасно й обидва
вважають оголошення новим) і коштує зайвого дубля в `listing_snapshots` —
прийнятно, бо лок на фільтр знімає найчастіший випадок, а історія від зайвого
рядка не псується.

**Зліпок пишеться лише на зміну.** Перший — разом із самим оголошенням, щоб
історія завжди мала точку відліку; далі — тільки коли змінилися ціна, валюта,
заголовок, опис або статус. Інакше таблиця росла б на десятки рядків за
годину на кожне оголошення (`docs/schema.md`). Це правило одне на обидві точки
входу: і на `save_many()` (бачили в видачі), і на `mark_status()` (перевірка
показала, що оголошення зникло).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import ColumnElement, ColumnExpressionArgument, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import ScalarSelect

from app.models import (
    Filter,
    FilterMatch,
    Listing,
    ListingPhoto,
    ListingSnapshot,
    ListingSource,
    ListingStatus,
    ListingWatch,
)
from app.olx import Offer
from app.olx.models import parse_mileage_thou

logger = logging.getLogger(__name__)

#: Усе, що не буква, не цифра й не пробіл, — у нормалізованому тексті зайве.
_NON_WORD_RE: Final = re.compile(r"[^\w\s]", re.UNICODE)


@dataclass(frozen=True, slots=True)
class StoredListing:
    """Що сталося з одним оголошенням під час запису."""

    listing_id: int
    olx_id: int
    #: Рядка в `listings` не було — оголошення нове **для всього сервісу**.
    #: ⚠️ Це не те саме, що «нове для фільтра»: див. `app/services/polling.py`.
    created: bool
    #: Змінилися ціна/заголовок/опис — записано новий зліпок в історію.
    changed: bool
    #: `created_time` оголошення; за ним працює вторинна відсічка новизни.
    published_at: datetime | None
    #: Ціна, яку щойно записали, і та, що була до запису. Друга — `None`, якщо
    #: оголошення бачимо вперше. Модуль сам нічого з ними не робить: чи
    #: вважати різницю приводом написати користувачеві, вирішує
    #: `app/services/price_drop.py`, а тут просто видно, що саме змінилося.
    price: Decimal | None = None
    currency: str | None = None
    previous_price: Decimal | None = None
    previous_currency: str | None = None


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """Стан оголошення в БД до запису — рівно те, що порівнюємо."""

    listing_id: int
    title: str
    description: str | None
    price: Decimal | None
    currency: str | None
    status: ListingStatus
    #: Пробіг у тисячах кілометрів — не з колонки `listings`, а з
    #: `listings.raw->'params'`: власної колонки в оголошення під нього немає,
    #: і заводити її заради порівняння не треба. `None` — «пробігу в
    #: оголошенні немає», і це не те саме, що нуль.
    mileage_thou: int | None = None


class ListingStore:
    """Збереження оголошень у спільну таблицю `listings`.

    Один екземпляр працює з одним джерелом: `source` задається при створенні й
    входить у ключ кожного запису (`uq_listings_source_olx_id`). Дефолт — OLX,
    тому жоден із наявних викликів не змінився; друге джерело (М10) створить
    свій екземпляр із власним значенням, а не додаватиме гілку сюди.
    """

    def __init__(self, session: AsyncSession, source: ListingSource = ListingSource.OLX) -> None:
        self._session = session
        self._source = source

    async def save_many(self, offers: Sequence[Offer]) -> list[StoredListing]:
        """Зберегти пачку оголошень; порядок результату збігається зі вхідним.

        Один upsert на оголошення, а не один на всю пачку: рішення «писати
        зліпок / переписувати фото» приймається поштучно, і масовий INSERT його
        не спрощує. За прохід це десятки запитів раз на кілька хвилин — не та
        ціна, заради якої варто ускладнювати логіку.
        """
        if not offers:
            return []
        previous = await self._load_previous(offer.id for offer in offers)
        return [await self._save(offer, previous.get(offer.id)) for offer in offers]

    async def _save(self, offer: Offer, previous: _Snapshot | None) -> StoredListing:
        values = _listing_values(offer, self._source)
        insertion = pg_insert(Listing).values(**values)
        upsert = insertion.on_conflict_do_update(
            # Ціль конфлікту — складений ключ, а не голий `olx_id`: з другим
            # джерелом те саме число більше не означає те саме оголошення
            # (`uq_listings_source_olx_id`, міграція `f9a2c47b8e13`).
            index_elements=[Listing.source, Listing.olx_id],
            # `first_seen_at` не оновлюємо ніколи — це мітка першої зустрічі.
            # Колонки ключа теж: вони й так дорівнюють тому, по чому знайшли рядок.
            set_=_upsert_set(insertion, values, self._source),
        ).returning(Listing.id)
        listing_id = await self._session.scalar(upsert)
        if listing_id is None:  # pragma: no cover — RETURNING завжди дає рядок
            raise RuntimeError(f"upsert оголошення {offer.id} не повернув id")

        mileage_thou = parse_mileage_thou(_raw_params(values.get("raw")))
        created = previous is None
        changed = previous is not None and _content_changed(previous, values, mileage_thou)
        # Перший зліпок пишеться разом із оголошенням, далі — лише на зміну.
        if created or changed:
            self._session.add(_snapshot_row(listing_id, values, mileage_thou))
        await self._sync_photos(listing_id, offer)

        return StoredListing(
            listing_id=listing_id,
            olx_id=offer.id,
            created=created,
            changed=changed,
            published_at=offer.created_time,
            price=values["price"],
            currency=values["currency"],
            previous_price=previous.price if previous else None,
            previous_currency=previous.currency if previous else None,
        )

    async def mark_status(self, listing_id: int, status: ListingStatus) -> bool:
        """Позначити стан, який видно не з видачі, а з перевірки оголошення.

        Друга точка входу в цей модуль — для трекінгу (`app/services/tracking.py`):
        410 і 404 тіла оголошення не повертають, тож `save_many()` тут
        незастосовний, а правило «зліпок лише на реальну зміну» має лишитися
        одним на весь сервіс. Повертає `True`, якщо стан справді змінився і в
        історію додано зліпок.

        `removed_at` проставляється лише для `removed`: 410 означає «оголошення
        точно було і зникло», а `unknown` — «перевірити не вдалося», і ставити
        йому дату зникнення означало б вигадати подію, якої ми не бачили.

        ⚠️ **Архівний рядок сюди не потрапляє, і це тримається вибіркою.**
        Метод пише стан без огляду на попередній, тож `unknown` від невдалої
        перевірки затер би `archived` — і рядок випав би з черги на видалення
        назавжди. Не пускає його `select_tracking_candidates`
        (`app/services/tracking.py`), яка виключає і `removed`, і `archived`;
        та сама доктрина, що й для «`unknown` не затирає `removed`».
        """
        current = await self._load_current(listing_id)
        if current is None:
            # Оголошення видалили з бази між вибіркою і перевіркою — не наша біда.
            logger.info("Оголошення %s зникло з бази — стан не оновлюю", listing_id)
            return False
        if current.status is status:
            return False

        values: dict[str, Any] = {"status": status}
        if status is ListingStatus.REMOVED:
            values["removed_at"] = func.now()
        await self._session.execute(
            update(Listing).where(Listing.id == listing_id).values(**values)
        )
        # Зміст лишається тим, який ми бачили востаннє: змінився саме стан.
        self._session.add(
            _snapshot_row(
                listing_id,
                {
                    "price": current.price,
                    "currency": current.currency,
                    "title": current.title,
                    "description": current.description,
                    "status": status,
                },
                # Пробіг переноситься з останнього відомого стану, а не
                # зчитується наново: тіла оголошення тут немає (410/404 його не
                # повертають), і `None` означав би «пробіг прибрали» — подію,
                # якої не було.
                current.mileage_thou,
            )
        )
        return True

    async def _load_previous(self, olx_ids: Iterable[int]) -> dict[int, _Snapshot]:
        """Стан відомих оголошень до запису — одним запитом на всю пачку.

        Вибірка звужена джерелом цього екземпляра: без цього оголошення
        AUTO.RIA зі збіжним числом виглядало б як «уже відоме» й гасило б
        сповіщення про справді нове (`created` рахується саме звідси).
        """
        ids = set(olx_ids)
        if not ids:
            return {}
        rows = await self._session.execute(
            select(
                Listing.olx_id,
                Listing.id,
                Listing.title,
                Listing.description,
                Listing.price,
                Listing.currency,
                Listing.status,
                Listing.raw,
            ).where(Listing.source == self._source, Listing.olx_id.in_(ids))
        )
        return {
            row.olx_id: _Snapshot(
                listing_id=row.id,
                title=row.title,
                description=row.description,
                price=row.price,
                currency=row.currency,
                status=row.status,
                mileage_thou=parse_mileage_thou(_raw_params(row.raw)),
            )
            for row in rows
        }

    async def _load_current(self, listing_id: int) -> _Snapshot | None:
        """Стан одного відомого оголошення — те саме, але за нашим id."""
        row = (
            await self._session.execute(
                select(
                    Listing.id,
                    Listing.title,
                    Listing.description,
                    Listing.price,
                    Listing.currency,
                    Listing.status,
                    Listing.raw,
                ).where(Listing.id == listing_id)
            )
        ).first()
        if row is None:
            return None
        return _Snapshot(
            listing_id=row.id,
            title=row.title,
            description=row.description,
            price=row.price,
            currency=row.currency,
            status=row.status,
            mileage_thou=parse_mileage_thou(_raw_params(row.raw)),
        )

    async def _sync_photos(self, listing_id: int, offer: Offer) -> None:
        """Привести `listing_photos` у відповідність до відповіді OLX.

        Зберігається **шаблон** посилання з `{width}x{height}` — підставити
        розмір можна будь-коли, а відновити шаблон із підставленого URL уже ні.

        Набір фото змінюється рідко, тому спершу порівнюємо і в переважній
        більшості проходів не робимо нічого. Коли зміна є — оновлюємо фото на
        своїх позиціях (`ON CONFLICT (listing_id, position)`) і прибираємо
        хвіст, що лишився від довшого набору. «Видалити все й вставити наново»
        було б простіше, але два одночасні проходи по спільному оголошенню
        зійшлися б на унікальному індексі позицій.

        ⚠️ **Рядки з незміненим URL не чіпаються.** Поки `phash` був порожній,
        перезапис `url` на позиції був безпечним; тепер він означав би, що
        порахований хеш лишився прив'язаним до **чужої** картинки. Тому:

        * у пачку потрапляють лише позиції, де URL справді інший (або яких
          раніше не було);
        * `WHERE` на `DO UPDATE` — другий рубіж на випадок, коли два проходи
          зійшлися на одному оголошенні: Postgres перезапише рядок, тільки якщо
          URL відрізняється й у момент самої вставки;
        * разом із новим URL скидаються `phash` і лічильник спроб — це вже
          інша картинка, і хеш до неї треба рахувати заново.
        """
        urls = [photo.link_template for photo in offer.photos]
        current = list(
            await self._session.scalars(
                select(ListingPhoto.url)
                .where(ListingPhoto.listing_id == listing_id)
                .order_by(ListingPhoto.position)
            )
        )
        if current == urls:
            return

        changed = [
            (position, url)
            for position, url in enumerate(urls)
            if position >= len(current) or current[position] != url
        ]
        if changed:
            rows = pg_insert(ListingPhoto).values(
                [
                    {"listing_id": listing_id, "url": url, "position": position}
                    for position, url in changed
                ]
            )
            await self._session.execute(
                rows.on_conflict_do_update(
                    index_elements=[ListingPhoto.listing_id, ListingPhoto.position],
                    set_={
                        "url": rows.excluded.url,
                        "phash": None,
                        "phash_attempts": 0,
                        "phash_error": None,
                    },
                    where=ListingPhoto.url.is_distinct_from(rows.excluded.url),
                )
            )
        if len(current) > len(urls):
            await self._session.execute(
                delete(ListingPhoto).where(
                    ListingPhoto.listing_id == listing_id, ListingPhoto.position >= len(urls)
                )
            )


def _listing_values(offer: Offer, source: ListingSource) -> dict[str, Any]:
    """`Offer` → колонки `listings`.

    `source` приходить параметром, а не з самого `Offer`: модель оголошення
    описує те, що віддав сайт, і знати, як цей сайт називається в нашій
    схемі, їй нізвідки.

    `last_seen_at` ставиться завжди: сам факт появи у видачі означає, що
    оголошення живе. `status` з тієї ж причини — `active`: у пошук потрапляють
    лише активні (`docs/olx-api/README.md`, §7).

    **Це єдина точка повернення оголошення в `active`** — і з `removed`, і з
    `archived`. Усі три шляхи, якими оголошення знову стає живим (прохід
    фільтра, трекінг, перевірка стеження), ідуть через `save_many()`, тобто
    через цей словник, а `on_conflict_do_update` переписує кожен його ключ.

    ⚠️ **`seller_name` і `raw` при поверненні заповнюються знову — і це
    нормально.** Архівування стерло їх тому, що оголошення зникло з OLX
    (§12.1); якщо OLX показує його знову, воно знову публічне, і ми знову
    бачимо рівно те, що бачить будь-хто. Строк починає йти заново з наступного
    зняття.
    """
    price = offer.price
    location = offer.location
    return {
        "source": source,
        "olx_id": offer.id,
        "url": offer.url,
        "title": offer.title,
        "description": offer.description or None,
        "price": price.value if price else None,
        "currency": _clip(price.currency, 3) if price else None,
        "published_at": offer.created_time,
        "refreshed_at": offer.last_refresh_time,
        "category_id": offer.category_id,
        "category_type": _clip(offer.category_type, 64),
        "region_id": location.region_id,
        "region_name": _clip(location.region_name, 120),
        "city_id": location.city_id,
        "city_name": _clip(location.city_name, 120),
        "district_id": location.district_id,
        "district_name": _clip(location.district_name, 120),
        "latitude": offer.latitude,
        "longitude": offer.longitude,
        "seller_id": offer.seller_id,
        "seller_name": _clip(offer.seller_name, 200),
        "seller_is_business": offer.business,
        "raw": offer.raw,
        "status": ListingStatus.ACTIVE,
        "last_seen_at": func.now(),
        # Обидві дати життєвого циклу зануляються разом зі статусом: інакше
        # оголошення, що повернулося, лишалося б `active` зі старим
        # `removed_at`, і прибиральник заархівував би його живим наступного ж
        # проходу (`app/services/lifecycle.py`).
        "removed_at": None,
        "archived_at": None,
        # Заділ під дедуплікацію (хвиля 3): самі колонки логікою MVP не
        # використовуються, але заповнювати їх треба вже зараз — інакше
        # пошук перепостів стартує з порожньою історією.
        "description_normalized": normalize_text(offer.description),
        "address_normalized": normalize_text(location.as_text),
    }


def _upsert_set(insertion: Any, values: dict[str, Any], source: ListingSource) -> dict[str, Any]:
    """Що оновлювати в уже відомому оголошенні.

    Колонки ключа не чіпаємо — вони й так дорівнюють тому, по чому знайшли
    рядок. `first_seen_at` у `values` немає зовсім: це мітка першої зустрічі.

    🔴 **AUTO.RIA: `published_at` — найстаріша з оцінок, а не остання.** Час
    публікації там відносний («5 днів тому»), і та сама картка в різні проходи
    дає різні мітки (`app/autoria/parsing.py`). `LEAST` тримає найстаршу — вона
    ближча до правди, бо парсер бере старшу межу, — і не дає даті «повзти»
    вперед щопроходу. Для OLX `created_time` точний, і там лишається як було.
    """
    update = {key: insertion.excluded[key] for key in values if key not in ("source", "olx_id")}
    if source == ListingSource.AUTO_RIA:
        update["published_at"] = func.least(Listing.published_at, insertion.excluded.published_at)
    return update


def _snapshot_row(
    listing_id: int, values: dict[str, Any], mileage_thou: int | None
) -> ListingSnapshot:
    """Рядок історії з того, що йде в `listings`.

    ⚠️ **Пробіг приходить окремим аргументом, а не ключем `values`.** Той
    словник — дослівно колонки `listings` (він їде у
    `pg_insert(Listing).values(**values)`), а власної колонки під пробіг в
    оголошення немає: він живе в `raw->'params'`. Зайвий ключ там упав би
    невідомою колонкою, а мовчазне `values.get("mileage_thou")` затерло б
    пробіг на `mark_status`, який складає свій словник без `raw`.
    """
    return ListingSnapshot(
        listing_id=listing_id,
        price=values["price"],
        currency=values["currency"],
        title=values["title"],
        description=values["description"],
        status=values["status"],
        mileage_thou=mileage_thou,
    )


def _content_changed(previous: _Snapshot, values: dict[str, Any], mileage_thou: int | None) -> bool:
    """Чи змінилося те, заради чого ведеться історія.

    Порівнюються лише поля зліпка. `last_refresh_time` сюди не входить
    навмисно: підняття оголошення — не зміна його змісту, а якби входило,
    зліпок писався б мало не на кожну перевірку.

    🔴 **Пробіг сюди входить — тобто зміна самого лише пробігу породжує новий
    зліпок.** Рішення свідоме, і ось його ціна проти користі.

    Проти `last_refresh_time` воно не суперечить, а спирається на ту саму
    засаду: критерій не «чи це часто міняється», а **«чи це зміст»**. Підняття
    оголошення змісту не міняє й трапляється щопроходу; правка пробігу міняє
    саме зміст і трапляється рідко — пробіг це твердження про річ, а не важіль
    торгу, як ціна. Продавець називає його раз, а виправляє хіба що коли
    помилився або коли авто наїздило за час продажу.

    ⚠️ **Ціна рішення — зайві рядки, і вона обмежена.** Кожен зліпок тягне за
    собою повні `title` й `description`, тож дірчастий ряд справді був би
    дешевшим. Але таблиця не росте безмежно: `listing_snapshots` зникає
    каскадом разом з оголошенням (`app/services/lifecycle.py`,
    `listing_archive_after_days` + `listing_delete_after_days` — 14 + 90 днів),
    тож стеля — це число правок пробігу за час життя оголошення, а не за час
    життя сервісу.

    🔴 **Чому дірчастий ряд тут не годиться взагалі.** Записувати пробіг лише
    попутно зі зміною ціни означало б втратити рівно ті спостереження, заради
    яких фіча й існує: скручений одометр — це випадок, коли міняється
    **самий лише** пробіг. Ряд, який мовчить саме там, де має сказати головне,
    не дешевший — він просто неправдивий.

    ⚠️ **`None != 0`, і тут це працює саме так.** Пробіг, що зник з оголошення
    (продавець прибрав поле), — це зміна, і зліпок про неї пишеться; але в
    ньому лежатиме `NULL`, а не нуль, і ряд покаже розрив, а не падіння до
    нуля (`parse_mileage_thou`, `app/olx/models.py`).
    """
    return (
        previous.title != values["title"]
        or previous.description != values["description"]
        # Decimal порівнюється за значенням, тож 4500 == 4500.00.
        or previous.price != values["price"]
        or previous.currency != values["currency"]
        or previous.status is not values["status"]
        or previous.mileage_thou != mileage_thou
    )


def _raw_params(raw: Any) -> Any:
    """`listings.raw` → його `params[]`, або `None`.

    Окрема функція, бо `raw` приходить із трьох різних місць (свіжий `Offer`,
    рядок бази, архівне оголошення з витертим тілом) і в жодному з них не
    гарантований: у не-OLX джерел він буває порожнім, а архівування
    (`app/services/lifecycle.py`, §12.1) стирає його навмисно. Перевірку типу
    тримаємо тут одну на всіх, а не повторюємо на кожному виклику.
    """
    if not isinstance(raw, Mapping):
        return None
    return raw.get("params")


def _clip(value: str | None, limit: int) -> str | None:
    """Обрізати рядок під довжину колонки.

    Довжини взяті з обмежень зовнішнього формату (`docs/schema.md`), але API
    OLX неофіційне: несподівано довга назва міста не має валити весь прохід
    опитування помилкою вставки.
    """
    if value is None:
        return None
    if len(value) <= limit:
        return value
    logger.warning("Значення довше за %s символів — обрізаю: %r", limit, value[: limit + 20])
    return value[:limit]


def normalize_text(value: str | None) -> str | None:
    """Текст без розділових знаків, зайвих пробілів і регістру.

    Саме в такому вигляді він лягає в `listings.description_normalized` і
    `listings.address_normalized`, і саме так його порівнюватиме `pg_trgm` при
    пошуку перепостів.

    Функція **публічна навмисно**: це єдина нормалізація тексту в проєкті, і
    другий її діалект був би не спрощенням, а тихим розходженням. Відсів за
    виключними словами (`app/services/exclusions.py`) проганяє через неї обидві
    сторони порівняння — і оголошення, і саме слово, — тому «iPhone-15» у
    видачі й «iphone 15» у фільтрі означають одне й те саме.

    >>> normalize_text("Продам iPhone-15,  ТЕРМІНОВО!")
    'продам iphone 15 терміново'
    """
    if not value:
        return None
    collapsed = " ".join(_NON_WORD_RE.sub(" ", value.lower()).split())
    return collapsed or None


def listing_is_visible(user_id: int, listing_id: int) -> ColumnElement[bool]:
    """Умова «це оголошення дійшло до цієї людини» — для `WHERE` будь-якого запиту.

    Шляхів рівно два, бо їх рівно два в продукті: фільтр приносить те, що
    з'явилося (`filter_matches`), стеження — те, що сталося з уже знайденим
    (`listing_watches`). `EXISTS`, а не `JOIN`: оголошення, знайдене трьома
    фільтрами людини, має лишитися однією відповіддю, і планувальник на
    `EXISTS` зупиняється на першому ж збігу.

    🔴 **Правило видимості одне на весь сервіс — і живе тут.** Його читають і
    бенчмарк ціни (`app/services/price_benchmark.py`), і «додати в обране»
    (`WatchService.create_for_listing`), і будь-хто наступний, кому дадуть
    голий `listing_id` ззовні. Друга копія умови розійшлася б із першою на
    першій же правці, і два маршрути про **те саме** оголошення почали б
    відповідати по-різному — 200 в одного, 404 в іншого.

    Модуль для цього правила той самий, у якому живе запис оголошень, і це
    навмисно: `listings` — глобальна таблиця, спільна для всіх користувачів, а
    «чиє це оголошення» — питання, яке виникає рівно тому, що вона глобальна.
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
    return seen_by_filter | watched


def watch_id_of(
    user_id: int, listing_id: ColumnExpressionArgument[int]
) -> ScalarSelect[int | None]:
    """Скалярний підзапит «id мого стеження за цим оголошенням, або NULL».

    Це позначка «в обраному» (`watch_id` у `FilterListingRead` і
    `NotificationListing`), і живе вона тут з тієї ж причини, що й
    `listing_is_visible()` поруч: питання одне («чи стежу я за цим?»), списків
    два (стрічка фільтра й історія сповіщень), і два незалежні підзапити з
    однаковим змістом розійшлися б мовчки.

    **Корельований підзапит, а не `LEFT JOIN`** — попри те, що індекс
    `uq_listing_watches_user_listing` унікальний і join не розмножив би рядків.
    Причина в тому, як цю колонку читають: обидва списки вже збирають рядок
    кількома `LEFT JOIN LATERAL` (фото, зліпки, доставки), і ще один join у той
    самий `FROM` доводиться протягувати крізь усі рівні — а в історії сповіщень
    сторінка ще й будується з групування, де зайва колонка у `FROM` міняє план
    запиту. Підзапит натомість лишається одним індексним пошуком на рядок і не
    втручається ні в порядок, ні в групування.

    `listing_id` приходить **виразом**, а не числом: у стрічці фільтра це
    `FilterMatch.listing_id`, в історії — `Notification.listing_id`, і
    підставляти сюди готове число нема звідки — рядків на сторінці багато.

    🔴 **`correlate()` тут обов'язковий, і без нього запит падає.** SQLAlchemy
    за замовчуванням корелює підзапит з **усіма** таблицями зовнішнього
    `FROM` — а в історії сповіщень `listing_watches` у цьому `FROM` уже є:
    там це **джерело події** (яке стеження її породило). Автокореляція
    вирішує, що `listing_watches` усередині — та сама таблиця, виносить її
    назовні, і від підзапиту не лишається жодного `FROM`:

    ```
    Select statement '<...>' returned no FROM clauses due to auto-correlation
    ```

    Помилка виникає лише на другому зі списків, тож у стрічці фільтра такий
    підзапит виглядав би цілком робочим. Явний `correlate()` каже: назовні
    виносити **тільки** оголошення, а власну `listing_watches` лишити всередині
    — це різні входження однієї таблиці, і склеювати їх не можна.
    """
    return (
        select(ListingWatch.id)
        .where(ListingWatch.user_id == user_id, ListingWatch.listing_id == listing_id)
        .correlate_except(ListingWatch)
        .scalar_subquery()
    )
