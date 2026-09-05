"""Оголошення — глобально дедупльована сутність.

Джерело записане в колонці `source`, і разом із `olx_id` воно й утворює
ключ оголошення. До міграції `f9a2c47b8e13` джерело було рівно одне (OLX)
і в схемі не називалося ніяк.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import (
    LISTING_SOURCE_ENUM,
    LISTING_STATUS_ENUM,
    ListingSource,
    ListingStatus,
    pg_enum,
)
from app.models.mixins import IdMixin

if TYPE_CHECKING:
    from app.models.filter_match import FilterMatch
    from app.models.listing_photo import ListingPhoto
    from app.models.listing_snapshot import ListingSnapshot
    from app.models.listing_watch import ListingWatch
    from app.models.notification import Notification


class Listing(IdMixin, Base):
    """Оголошення, яке ми хоч раз побачили у видачі джерела.

    Зберігається **один раз на весь сервіс**, а не по копії на користувача:
    те саме оголошення зазвичай підходить під фільтри різних людей. Зв'язок
    «кого чим знайшли» живе в `filter_matches`.

    Через це видалення користувача оголошення не чіпає — жоден FK з `listings`
    на `users` не веде.
    """

    __tablename__ = "listings"
    __table_args__ = (
        # Ключ оголошення — **складений**: «джерело + його власний id». До
        # міграції `f9a2c47b8e13` унікальним був голий `olx_id`, і цим схема
        # стверджувала, що джерело рівно одне. Лічильники сайтів незалежні,
        # тож збіг числових id між OLX і AUTO.RIA — питання часу, а не
        # ймовірності; при голому `UNIQUE` друге з двох таких оголошень просто
        # не записалося б.
        #
        # Ім'я задане явно: конвенція `uq` (`app/models/base.py`) бере лише
        # першу колонку й дала б `uq_listings_source` — ім'я, за яким не видно,
        # що ключ складений.
        #
        # ⚠️ Порядок колонок значущий. `source` попереду, бо саме такий префікс
        # обслуговує ще й вибірки «все з одного джерела» (`WHERE source = …`) —
        # окремий індекс під них не потрібен. У зворотному порядку
        # (`olx_id, source`) індекс для цих вибірок був би марний, а користі
        # від нього рівно стільки ж: обидва однаково закривають upsert, який
        # завжди приходить з обома колонками.
        UniqueConstraint("source", "olx_id", name="uq_listings_source_olx_id"),
        # Нечітке порівняння описів для майбутньої дедуплікації:
        # `WHERE description_normalized % $1` / `similarity(...) > 0.8`.
        Index(
            "ix_listings_description_normalized_trgm",
            "description_normalized",
            postgresql_using="gin",
            postgresql_ops={"description_normalized": "gin_trgm_ops"},
        ),
        # Прибиральник: «активні оголошення, яких давно не було у видачі».
        Index("ix_listings_status_last_seen_at", "status", "last_seen_at"),
        # Два кроки життєвого циклу (`app/services/lifecycle.py`). Окремі від
        # індексу вище: там ключ `last_seen_at`, а тут дати зняття й
        # архівування — одним складеним на всі три не обійтися. Часткові, бо
        # рядок без відповідної дати у вибірку не потрапляє ніколи, а таких
        # (усі `active`) — переважна більшість таблиці.
        Index(
            "ix_listings_status_removed_at",
            "status",
            "removed_at",
            postgresql_where="removed_at IS NOT NULL",
        ),
        Index(
            "ix_listings_status_archived_at",
            "status",
            "archived_at",
            postgresql_where="archived_at IS NOT NULL",
        ),
        # Найчастіший вид перепосту — те саме оголошення від того самого
        # продавця, тож пошук кандидатів у дублікати починається звідси
        # (`app/dedup/detector.py`). Частковий: `seller_id` бува́є NULL.
        Index("ix_listings_seller_id", "seller_id", postgresql_where="seller_id IS NOT NULL"),
        # Обхід дублікатів у зворотний бік: усі клони одного оригіналу.
        Index(
            "ix_listings_duplicate_of_id",
            "duplicate_of_id",
            postgresql_where="duplicate_of_id IS NOT NULL",
        ),
        # Щогодинна агрегація цін (`app/services/price_aggregates.py`): вибірка
        # «придатні до агрегації оголошення за останні N днів». Без нього це
        # seq-scan по всій таблиці щогодини — на 500k рядків планувальник
        # відкидав 491k із 500k, щоб залишити 9k.
        #
        # ⚠️ Ключ — сирий `published_at`, а **не** вираз доби, хоч запит
        # фільтрує саме за виразом. Історично інакше й не виходило: голий
        # `cast(published_at, Date)` залежить від часового поясу сесії, тобто
        # він STABLE, а не IMMUTABLE, і Postgres відмовлявся будувати по ньому
        # індекс узагалі («functions in index expression must be marked
        # IMMUTABLE»).
        #
        # Після закріплення поясу (`price_aggregates.day_expression()` —
        # `AT TIME ZONE 'UTC'`) вираз став IMMUTABLE, тож індекс **по ньому вже
        # можливий**. Його свідомо не міняли: індекс по сирій колонці робить ту
        # саму роботу (планувальник бере його, бачачи діапазон по самій колонці
        # — його в запиті й додано, з запасом ±1 доба), а перебудова індексу на
        # живій таблиці — окрема задача з окремою ціною. Якщо колись
        # знадобиться точніший план, вираз для цього вже придатний.
        #
        # Частковий за трьома умовами тієї самої вибірки: рядок без ціни,
        # без валюти чи позначений дублікатом у неї не потрапляє ніколи, а
        # таких помітна частка таблиці — індекс виходить відчутно меншим.
        Index(
            "ix_listings_price_aggregation",
            "published_at",
            postgresql_where=(
                "price IS NOT NULL AND currency IS NOT NULL AND duplicate_of_id IS NULL"
            ),
        ),
    )

    # ── Ідентифікація ────────────────────────────────────────────────────
    #: Сайт, з якого прийшло оголошення. `NOT NULL` з дефолтом `'olx'`: усі
    #: рядки, накопичені до появи другого джерела, — з OLX за побудовою, і
    #: дефолт лишається чинним для поллера OLX, який про цю колонку не знає
    #: нічого (`app/services/listings.py`).
    source: Mapped[ListingSource] = mapped_column(
        pg_enum(ListingSource, LISTING_SOURCE_ENUM),
        server_default=ListingSource.OLX.value,
        nullable=False,
    )
    #: Id оголошення **у його джерелі** — `data.id` з OLX API для `source='olx'`.
    #: BIGINT: id уже близькі до 10^9 і ростуть, а id фотографій (та сама шкала
    #: лічильників) вже перевищили int32.
    #:
    #: ⚠️ **Ім'я історичне й ширше за себе.** Сам по собі не унікальний — див.
    #: `uq_listings_source_olx_id` вище; унікальна пара з `source`. Для другого
    #: джерела тут лежатиме id AUTO.RIA, а не OLX, і назва колонки цього не
    #: показує. Перейменування на `external_id` свідомо відкладене (роадмап
    #: §2.5.2, крок 2): воно зачіпає три публічні схеми відповіді, ключ
    #: вихідного вебхука й згенерований `schema.d.ts` — окрема правка з власною
    #: ціною. Названо технічним боргом у §7.9.
    olx_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    url: Mapped[str] = mapped_column(nullable=False)

    # ── Вміст ────────────────────────────────────────────────────────────
    title: Mapped[str] = mapped_column(nullable=False)
    description: Mapped[str | None]
    #: OLX віддає ціну всередині `params[key=price]`, тому розкладаємо самі.
    price: Mapped[Decimal | None]
    #: ISO-4217: UAH, USD, EUR.
    currency: Mapped[str | None] = mapped_column(String(3))
    #: `created_time` з API — коли оголошення створили.
    published_at: Mapped[datetime | None]
    #: `last_refresh_time` — коли його востаннє «підняли». Не те саме, що
    #: `published_at`, і саме за ним OLX сортує видачу (див. docs/olx-api).
    refreshed_at: Mapped[datetime | None]

    category_id: Mapped[int | None] = mapped_column(Integer)
    #: `category.type` з API: "electronics", "real_estate" тощо.
    category_type: Mapped[str | None] = mapped_column(String(64))

    # ── Локація ──────────────────────────────────────────────────────────
    region_id: Mapped[int | None] = mapped_column(Integer)
    region_name: Mapped[str | None] = mapped_column(String(120))
    city_id: Mapped[int | None] = mapped_column(Integer)
    city_name: Mapped[str | None] = mapped_column(String(120))
    district_id: Mapped[int | None] = mapped_column(Integer)
    district_name: Mapped[str | None] = mapped_column(String(120))
    #: Координати з `map.lat` / `map.lon`. OLX округлює їх до району, тож це
    #: орієнтир, а не точна адреса. Double, а не Numeric: рахунок наближений.
    latitude: Mapped[float | None] = mapped_column(Double)
    longitude: Mapped[float | None] = mapped_column(Double)

    # ── Продавець ────────────────────────────────────────────────────────
    seller_id: Mapped[int | None] = mapped_column(BigInteger)
    seller_name: Mapped[str | None] = mapped_column(String(200))
    #: `business` з API: приватна особа чи компанія.
    seller_is_business: Mapped[bool | None] = mapped_column(Boolean)

    # ── Сире тіло відповіді ──────────────────────────────────────────────
    #: **Не** вся відповідь OLX, а лише дозволені ключі — `RAW_KEPT_KEYS` в
    #: `app/olx/models.py`. Відсів робить `Offer.from_api`, на вході: цілий
    #: item тягнув за собою `user` і `contact`, тобто персональні дані
    #: продавця, яких ми ніде не читаємо (§12.1, місія М1). Що саме лишається
    #: і чому — у докстрингу поруч з константою.
    raw: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))

    # ── Трекінг стану ────────────────────────────────────────────────────
    first_seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)
    status: Mapped[ListingStatus] = mapped_column(
        pg_enum(ListingStatus, LISTING_STATUS_ENUM),
        server_default=ListingStatus.ACTIVE.value,
        nullable=False,
    )
    removed_at: Mapped[datetime | None]
    #: Коли оголошення сховали в архів і вичистили з нього персональні дані.
    #: ⚠️ **Окрема дата від `removed_at`, а не її заміна**: перша — коли
    #: зникло з OLX, друга — коли ми його сховали. Від першої рахується строк
    #: до архіву, від другої — строк до видалення (`app/services/lifecycle.py`).
    #: Обидві зануляються, якщо оголошення повернулося у видачу.
    archived_at: Mapped[datetime | None]

    # ── Заділ під дедуплікацію (у MVP лише існує) ────────────────────────
    #: Опис без HTML, розділових знаків, зайвих пробілів і в нижньому
    #: регістрі — саме за ним працює trigram-порівняння.
    description_normalized: Mapped[str | None]
    #: Так само нормалізована адреса (регіон + місто + район одним рядком).
    address_normalized: Mapped[str | None]
    #: Заповнюється, коли оголошення визнано перепостом іншого. `SET NULL`
    #: при видаленні оригіналу: клон має лишитися, просто перестане бути клоном.
    duplicate_of_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="SET NULL")
    )

    duplicate_of: Mapped[Listing | None] = relationship(
        remote_side="Listing.id", back_populates="duplicates"
    )
    duplicates: Mapped[list[Listing]] = relationship(back_populates="duplicate_of")
    photos: Mapped[list[ListingPhoto]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ListingPhoto.position",
    )
    snapshots: Mapped[list[ListingSnapshot]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", passive_deletes=True
    )
    matches: Mapped[list[FilterMatch]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", passive_deletes=True
    )
    watches: Mapped[list[ListingWatch]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", passive_deletes=True
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return (
            f"<Listing id={self.id} source={self.source} olx_id={self.olx_id} status={self.status}>"
        )
