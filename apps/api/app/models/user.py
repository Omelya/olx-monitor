"""Користувач сервісу."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.mixins import IdMixin, TimestampMixin

#: Вигляд для тих, хто нічого не обирав. Рядки: у них більше місця під назву,
#: і саме такий список тут був до появи вибору.
#:
#: Словник живе в моделі, а не в схемі, бо напрямок залежностей у проєкті
#: односторонній — схеми імпортують з `app.models` (див. `schemas/channel.py`,
#: `schemas/watch.py`), не навпаки. Тип для валідації — `ListView` у
#: `app/schemas/user.py`, і він побудований з цього ж кортежу.
#: Анотація — `Literal`, а не `str`: значення їде дефолтом у поле схеми
#: `list_view: ListView` (`app/schemas/user.py`), а туди звичайний `str`
#: не підходить за типом.
DEFAULT_LIST_VIEW: Literal["list"] = "list"

#: Обидва допустимі вигляди списку оголошень.
LIST_VIEWS: tuple[str, ...] = ("list", "grid")


class Plan(StrEnum):
    """Полиця, на якій сидить користувач.

    Дві осі й два значення — рівно те, що описано в `app/services/plans.py`,
    де живуть і самі числа. Тут — лише словник допустимих назв.

    `StrEnum`, але колонка при цьому звичайний `String(16)`, а не `pg_enum`:
    див. коментар до `User.plan`.
    """

    #: 3 фільтри, 3 стеження, мінімальний інтервал — 6 год.
    FREE = "free"
    #: 10 фільтрів, 20 стежень, мінімальний інтервал — 3 хв. Її числа — це
    #: буквально стеля з конфіга, тому вона ж і дефолт: невідома чи невиставлена
    #: полиця не має нікому нічого відбирати.
    PAID = "paid"


#: Полиця для тих, кому її ніхто не виставляв, — і для **всіх, хто вже є**.
#:
#: 🔴 Дефолт саме `paid`, і це не щедрість, а відсутність зміни: ліміти цієї
#: полиці — це буквально глобальні `max_active_filters_per_user` і
#: `min_check_interval_seconds`, які досі діяли для всіх. Дефолт `free`
#: означав би, що в мить деплою міграції людина з сімнадцятьма фільтрами
#: втрачає чотирнадцять із них. Продавати треба нове, а не забирати наявне.
DEFAULT_PLAN: Plan = Plan.PAID

#: Усі полиці — для місць, яким потрібен перелік, а не одне значення.
PLANS: tuple[Plan, ...] = tuple(Plan)

if TYPE_CHECKING:
    from app.models.email_address import EmailAddress
    from app.models.filter import Filter
    from app.models.listing_watch import ListingWatch
    from app.models.notification import Notification
    from app.models.notification_channel import NotificationChannel
    from app.models.telegram_account import TelegramAccount


class User(IdMixin, TimestampMixin, Base):
    """Обліковий запис: реєстрація через email + пароль."""

    __tablename__ = "users"

    #: Нормалізований (lowercase, обрізаний) email — за це відповідає рівень
    #: застосунку, БД лише тримає унікальність.
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    #: Хеш пароля разом з алгоритмом і сіллю (PHC-рядок, напр. argon2id).
    password_hash: Mapped[str] = mapped_column(nullable=False)
    #: Деактивований користувач лишається в БД, але не логіниться і не
    #: отримує сповіщень — воркер має перевіряти цей прапорець.
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    #: Адміністратор сервісу: єдина ознака підвищених прав, яка тут є.
    #:
    #: 🔴 `server_default="false"` — і це навмисно **протилежно** сусідній
    #: колонці `plan`, у якої дефолт `paid`. Там fail-open, бо мовчазна зміна
    #: дефолту відбирала б у наявних людей ліміти, які в них уже були: не
    #: чіпати нікого означає віддати всім ширшу полицю. Тут навпаки,
    #: fail-closed: не чіпати нікого означає **не видати** прав нікому. Права
    #: не мають з'являтися мовчки — помилка в бік «зайвий адміністратор»
    #: коштує незрівнянно дорожче за помилку в бік «адміністратора немає».
    #:
    #: **Як стають першим адміном.** Руками в базі, рівно тим самим способом,
    #: яким виставляється полиця (див. `app/services/plans.py`):
    #: `UPDATE users SET is_admin = true WHERE email = '…'`. Ендпоінта
    #: «зробити адміном» немає й не має бути, поки немає адмінки з власним
    #: гейтом: перший же ендпоінт, який видає цю ознаку, дозволив би
    #: будь-кому зробити адміном себе.
    #:
    #: Ролей, груп і матриці прав тут немає навмисно — потрібен один
    #: перемикач, а не система прав під два майбутніх маршрути. Перевіряє
    #: його `get_admin_user` (`app/api/deps.py`), і **тільки** він.
    is_admin: Mapped[bool] = mapped_column(Boolean, server_default="false", nullable=False)
    #: Момент останньої зміни пароля. Токени, видані РАНІШЕ за цю мітку,
    #: вважаються недійсними (`AuthService`) — саме так зміна пароля розлогінює
    #: інші пристрої. `NULL` = пароль не міняли з моменту реєстрації, тож
    #: відсіювати нема чого.
    #:
    #: Чому колонка, а не denylist у Redis: той fail-open (див.
    #: `app/core/token_store.py`), тобто при недоступному Redis перевірка
    #: мовчки пропускається. Для logout це прийнятний компроміс, а тут — ні:
    #: пароль міняють саме тоді, коли підозрюють злам, і механізм не має
    #: відмовляти рівно в цей момент. БД у цій перевірці й так на шляху —
    #: `get_active_user` читає користувача на кожен запит.
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: Момент, коли людина довела, що ця скринька її. `NULL` — не доведено, і
    #: тоді закриті **створення** (`VerifiedUser` у `app/api/deps.py`): нових
    #: фільтрів і каналів, поки пошта не підтверджена, не з'являється.
    #:
    #: Читати, редагувати, вимикати й видаляти можна й без підтвердження — див.
    #: докстрінг `get_verified_user`.
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Одноразовий код підтвердження з листа. `NULL` після використання —
    #: рівно як `email_addresses.confirm_token` (гарантії ті самі, див.
    #: `app/services/email_verification.py`).
    email_verify_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    email_verify_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Коли **успішно** пішов останній лист підтвердження. На цій мітці стоїть
    #: пауза між листами (`_VERIFICATION_MIN_INTERVAL`), тому вона окрема, а не
    #: обчислена з `email_verify_token_expires_at`: строк коду міряється
    #: годинами, пауза — секундами, і зв'язувати їх означало б ламати одне,
    #: правлячи інше. Невдала відправка мітку не чіпає — інакше збій SMTP
    #: замикав би кнопку «надіслати ще раз» на хвилину даремно.
    email_verify_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: Яким виглядом списку оголошень людина користується: `list` (рядки) або
    #: `grid` (плитка). Налаштування інтерфейсу, але зберігається на сервері, а
    #: не в `localStorage`: обіцянка звучить як «обрав плитку — завжди бачиш
    #: плитку», а `localStorage` тримається одного браузера й гасне разом із
    #: очищенням даних сайту. З колонкою вибір їде за людиною на телефон і на
    #: чужий ноутбук.
    #:
    #: Окрема колонка, а не JSONB `preferences`: набір налаштувань зараз рівно
    #: один і форма його відома — те саме міркування, що й для
    #: `filters.exclude_words` (див. `app/models/filter.py`). Коли їх стане
    #: більше, кожне так само отримає ім'я й тип, а не рядок у безтиповій мапі.
    #:
    #: Значення валідує рівень застосунку (`ListView` у `app/schemas/user.py`);
    #: БД тримає лише `NOT NULL` і дефолт, щоб наявні рядки не стали `NULL`.
    list_view: Mapped[str] = mapped_column(
        String(16), server_default=DEFAULT_LIST_VIEW, nullable=False
    )

    #: Полиця, на якій сидить людина: `free` чи `paid` (словник — `Plan`).
    #: Самі числа полиць живуть в одному місці — `PlanLimits.resolve()`
    #: (`app/services/plans.py`), і читати їх треба звідти, а не тлумачити цю
    #: колонку на місці виклику.
    #:
    #: 🔴 `server_default` — `paid`, тобто всі наявні рядки отримують полицю,
    #: тотожну тому, що в них уже було: її ліміти читаються з тих самих
    #: глобальних `max_active_filters_per_user` і `min_check_interval_seconds`
    #: (`app/core/config.py`), які досі діяли для всіх. Міграція нікому нічого
    #: не забирає — це вимога сумісності, а не налаштування.
    #:
    #: `NOT NULL` з дефолтом, а не `NULL` = «як у всіх» (як зроблено в порогах
    #: ціни, `app/models/filter.py`): там `NULL` означає «слідувати за
    #: дефолтом сервісу, якщо він зміниться», і це правильно для порога, який
    #: людина не налаштовувала. Тут значення протилежне за природою — полиця
    #: не «не налаштована», вона в людини завжди рівно одна, і в неї є ім'я.
    #: Порожня полиця не мала б сенсу ні в звіті, ні в майбутньому рахунку.
    #:
    #: `String(16)`, а не `pg_enum`, — за зразком `list_view` і з тієї ж
    #: причини: у проєкті нативний enum тримають для станів сутності
    #: (`watch_status`, `notification_type`), де перехід між значеннями і є
    #: логікою. Полиця ж — словник, який продукт майже напевно ще двічі
    #: перегляне, і третя полиця не має коштувати міграції типу. За словником
    #: стежить рівень застосунку (`UserPlan` у `app/schemas/user.py`).
    plan: Mapped[str] = mapped_column(String(16), server_default=DEFAULT_PLAN.value, nullable=False)

    #: Момент, коли людина видалила акаунт. `NULL` — живий обліковий запис.
    #:
    #: Це **м'яке видалення**: рядок лишається в базі, але акаунт перестає
    #: існувати з погляду всього іншого — токени не приймаються
    #: (`AuthService.get_active_user`), фільтри не опитуються
    #: (`app/services/polling.py`), сповіщення не доставляються
    #: (`app/services/delivery.py`). Повернути його можна входом протягом
    #: `ACCOUNT_RESTORE_WINDOW_DAYS` (`POST /auth/restore`), після чого
    #: щоденне прибирання (`app/tasks/accounts.py`) видаляє рядок остаточно.
    #:
    #: Окрема колонка, а не `is_active = false`: деактивація — це рішення
    #: сервісу про чужий акаунт, а видалення — рішення людини про власний, і
    #: в них різні наслідки. Головна різниця в тому, що видалення має **строк**:
    #: `is_active` сам по собі не сказав би, коли рядок можна прибирати.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    telegram_accounts: Mapped[list[TelegramAccount]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    email_addresses: Mapped[list[EmailAddress]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    channels: Mapped[list[NotificationChannel]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    filters: Mapped[list[Filter]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    listing_watches: Mapped[list[ListingWatch]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r}>"
