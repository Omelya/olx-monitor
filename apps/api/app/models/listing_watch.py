"""Стеження за окремим оголошенням."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Numeric,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import settings
from app.models.base import Base
from app.models.enums import WATCH_STATUS_ENUM, WatchStatus, pg_enum
from app.models.mixins import IdMixin, TimestampMixin

if TYPE_CHECKING:
    from app.models.listing import Listing
    from app.models.notification import Notification
    from app.models.user import User

#: Дефолтна періодичність перевірки — 1 година, і це **пресет** із
#: `app/schemas/watch.py`. Частіше за фільтр (5 хв) немає сенсу: фільтр читає
#: видачу пачкою по 50 оголошень за запит, а стеження — це один запит в OLX на
#: одне оголошення.
#:
#: ⚠️ Тут навмисно саме те значення, яке можна обрати у формі. Спершу дефолтом
#: стояли 30 хвилин — розумна оцінка, але **не пресет**, тобто єдиний спосіб
#: отримати рядок із непресетним періодом в обхід API (сидка, ручний INSERT,
#: імпорт). Приведено міграцією `e1c2a97f4b30`; при зміні переліку пресетів це
#: значення міняється разом з ним, і `CHECK_INTERVAL_PRESETS` тримає перелік.
DEFAULT_CHECK_INTERVAL_SECONDS: Final = 3600

#: Скільки триває відстрочка після 410, перш ніж стеження стає `deleted`.
#: OLX віддає 410 і на оголошення, зняте самим продавцем «на паузу», — такі
#: повертаються далеко не завжди того ж дня (виїхав, домовляється з покупцем,
#: чекає на завдаток), і ховати їх одразу означало б рвати стеження на рівному
#: місці. Тому відстрочка — **два тижні**.
#:
#: ⚠️ **Значення живе в `Settings`** (`watch_removed_grace_period_seconds`), а
#: не тут: довжину відстрочки може знадобитися підрізати на проді, не чекаючи
#: релізу. Читати її решта коду має саме звідси — це єдина точка, у якій
#: секунди з конфіга стають `timedelta`.
#:
#: ⚠️ Довжина відстрочки **не множить трафік у стільки ж разів**: крок
#: перевірки в ній росте сходинками (`grace_check_interval()` у
#: `app/services/watches.py`), тож два тижні коштують 54 запити на одне
#: зняття, а не 335. Змінюючи відстрочку, дивись на сходинки разом із нею.
REMOVED_GRACE_PERIOD: Final = timedelta(seconds=settings.watch_removed_grace_period_seconds)

#: Та сама відстрочка в секундах — рівно для відповіді API.
#:
#: ⚠️ **Обчислюється з `REMOVED_GRACE_PERIOD`, а не пишеться числом.** Це
#: обіцянка, яку сервіс дає людині в трьох каналах сповіщень і на двох
#: сторінках веба, і всі вони мають називати одне число. Раніше фронтенд
#: дзеркалив його в себе (`apps/web/src/lib/watches/grace.ts`), бо в контракті
#: тривалості не було: у `WatchRead` лишався тільки `removed_at`, тобто початок
#: відстрочки без її довжини. Тепер довжина їде у відповіді — і зміна
#: відстрочки правиться тут одним рядком.
REMOVED_GRACE_PERIOD_SECONDS: Final = int(REMOVED_GRACE_PERIOD.total_seconds())


class ListingWatch(IdMixin, TimestampMixin, Base):
    """Людина стежить за конкретним оголошенням: ціна, вміст, зняття.

    **Окрема сутність, а не режим фільтра.** Фільтр — це пошуковий запит:
    `params`, звірка значень проти довідника категорій, `warnings`, п'ять
    рубежів новизни в `app/services/polling.py` і власна форма. Для стеження за
    одним оголошенням не годиться жоден із цих механізмів, тож спроба вкласти
    його у фільтр розповзлася б `if kind == ...` по всьому тому коду.

    `listing_id` — NOT NULL, і `olx_id` поруч **не дублюється**. Рядок
    створюється вже після того, як ендпоінт сходив в OLX, переконався, що
    оголошення існує, і записав його через `ListingStore`, — тобто `listing_id`
    відомий у момент створення. Друга копія `olx_id` економила б один
    індексований join у вибірці воркера й натомість давала б два джерела
    правди, які можуть розійтися.

    Оголошення при цьому спільне для всього сервісу (`docs/schema.md`), тож
    двоє різних людей стежать за ним незалежно — кожен зі своїм періодом і
    своїми прапорцями. Захищає від другого рядка на ту саму пару
    `UNIQUE (user_id, listing_id)`: повторна спроба має віддати `409`.

    ⚠️ **404 стану не міняє.** Це наскрізна доктрина репозиторію
    (`docs/schema.md`, `app/services/tracking.py`, §7 розвідки в
    `docs/olx-api/`): 410 означає «оголошення точно було і зникло», а 404 — «id
    не резолвиться», і з другого не випливає нічого: оголошення могло не
    існувати ніколи, а могло бути давно вичищене. Тому двотижневу відстрочку
    (`REMOVED_GRACE_PERIOD`) запускає **тільки 410**; 404 лишає `status`
    і `removed_at` як були, як і будь-яка інша невдала перевірка (мережа, 5xx,
    бан).
    """

    __tablename__ = "listing_watches"
    __table_args__ = (
        CheckConstraint("check_interval_seconds > 0", name="check_interval_positive"),
        # Стеження, яке не сповіщає ні про що, — це витрачені запити в OLX і
        # мовчання замість фічі. Форма на рівні API не дасть зняти всі три
        # прапорці, але єдине місце, де це справді неможливо, — тут.
        CheckConstraint(
            "notify_price OR notify_content OR notify_removed",
            name="at_least_one_notify",
        ),
        # Поріг і його валюта живуть тільки разом: «нижче 20 000» без валюти
        # неможливо порівняти з ціною, а валюта без числа нічого не означає.
        # Одна умова замість двох nullable-полів, за якими довелося б стежити
        # кожному читачеві.
        CheckConstraint(
            "(target_price IS NULL) = (target_currency IS NULL)",
            name="target_price_currency_together",
        ),
        CheckConstraint("target_price IS NULL OR target_price > 0", name="target_price_positive"),
        Index("ix_listing_watches_user_id", "user_id"),
        # Головний запит воркера: «за якими стеженнями пора сходити в OLX».
        # Точний аналог `ix_filters_active_last_checked_at`, і частковий з тієї
        # ж причини: призупинені стеження воркера не цікавлять ніколи, а
        # `deleted` — це фінальний стан, оголошення не повернулося за всю
        # відстрочку й перевіряти його більше немає сенсу.
        Index(
            "ix_listing_watches_due",
            "last_checked_at",
            postgresql_where="is_active AND status <> 'deleted'",
        ),
        # Зворотний бік: хто стежить за цим оголошенням.
        Index("ix_listing_watches_listing_id", "listing_id"),
        # Одна людина не стежить за одним оголошенням двічі.
        Index("uq_listing_watches_user_listing", "user_id", "listing_id", unique=True),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    listing_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False
    )
    check_interval_seconds: Mapped[int] = mapped_column(
        server_default=text(str(DEFAULT_CHECK_INTERVAL_SECONDS)), nullable=False
    )

    #: Будь-яка зміна ціни, і вниз, і вгору. Це навмисно не `price_drop`
    #: фільтрів: людина обрала конкретне оголошення й хоче знати, що з ним
    #: відбувається, а не отримати «достатньо велику знижку».
    notify_price: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    #: Опис **і заголовок** — одна подія на двох. Розділяти їх немає за чим:
    #: правлять їх зазвичай разом, і два сповіщення про одну правку — це спам.
    notify_content: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    #: Зняття оголошення — і, як наслідок, його відновлення у відстрочці.
    #: Прапорець один: хто просив сказати про зникнення, той хоче почути й що
    #: воно повернулося.
    notify_removed: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)

    #: Цільова ціна: «скажи, коли впаде нижче 20 000 ₴». `NULL` — порога немає,
    #: і стеження поводиться рівно як до появи цієї колонки.
    #:
    #: 🔴 **Поріг глушить, а не породжує події.** Він не додає нового типу
    #: сповіщення й не вмикається замість `notify_price`: подія `price_change`
    #: складається тими самими правилами, що й раніше, а поріг лише вирішує,
    #: чи варто про неї писати. Тому «поріг + вимкнений `notify_price`» — це
    #: мовчання, а не «сповіщати тільки про поріг»: людина, яка не хоче чути
    #: про ціну, не має чути про неї й через друге поле.
    #:
    #: **Валюта зберігається поруч, і це не надмірність.** «Нижче 20 000 ₴» не
    #: має сенсу для оголошення в доларах, а валюту оголошення продавець
    #: цілком може перевиставити. Без власної валюти порога число мовчки
    #: змінило б зміст — з 20 000 ₴ на 20 000 $. Правило порівняння при цьому
    #: одне на весь сервіс: порівнюємо лише порівнянне (`prices_comparable()`
    #: в `app/notifications/events.py`), а непорівнянне поріг не глушить —
    #: див. `app/services/watches.py`.
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    #: Валюта порога — та, що була в оголошення в момент, коли поріг задали.
    #: Довжина як у `listings.currency`: це та сама величина.
    target_currency: Mapped[str | None] = mapped_column(String(3))

    #: Людина може призупинити стеження, не видаляючи його.
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    status: Mapped[WatchStatus] = mapped_column(
        pg_enum(WatchStatus, WATCH_STATUS_ENUM),
        server_default=WatchStatus.ACTIVE.value,
        nullable=False,
    )
    #: Коли отримали 410 — початок двотижневої відстрочки. `NULL` у станах
    #: `active`; у `deleted` лишається як мітка «зникло ось тоді».
    removed_at: Mapped[datetime | None]
    #: Коли воркер востаннє ходив в OLX за цим стеженням (успішно чи ні).
    #: `NULL` — жодного разу; такі перевіряються першими.
    last_checked_at: Mapped[datetime | None]

    user: Mapped[User] = relationship(back_populates="listing_watches")
    listing: Mapped[Listing] = relationship(back_populates="watches")
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="watch", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return (
            f"<ListingWatch id={self.id} user_id={self.user_id} "
            f"listing_id={self.listing_id} status={self.status}>"
        )
