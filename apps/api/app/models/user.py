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


class Role(StrEnum):
    """Роль користувача в адмініструванні сервісу.

    Три значення замість колишнього одного прапорця `is_admin`, і причина не в
    тому, що ролей «має бути більше». Причина в тому, що адмінська частина
    сервісу складається з дій **різної ціни помилки**: подивитися метрику й
    заблокувати спамера — це те, що можна довірити черговому; переставити
    людині полицю, роздати права, зазирнути в чужі дані — ні. Один прапорець
    примушував би видавати друге, коли треба лише перше.

    Порядок значень тут — зростання прав, і кожне наступне **включає**
    попереднє: суперадмін уміє все, що модератор. Ієрархія жорстка й
    зашита в залежності (`app/api/deps.py`), а не в матрицю дозволів: матриця
    потрібна, коли ролі перетинаються частково, а тут вони вкладені.

    `StrEnum`, але колонка при цьому звичайний `String(16)`, а не `pg_enum`:
    див. коментар до `User.role`.
    """

    #: Звичайний користувач. Дефолт: адмінських прав немає ні в кого, поки їх
    #: не видали явно.
    USER = "user"
    #: Читання адмінських метрик плюс блокування/розблокування користувачів.
    #: Нічого незворотного: заблоковане розблоковується тією ж кнопкою.
    MODERATOR = "moderator"
    #: Усе, що вміє модератор, плюс зміна полиці, видача ролей і перегляд
    #: вмісту чужих даних. Дії цієї ролі незворотні або близькі до того.
    SUPERADMIN = "superadmin"


#: Роль для тих, кому її ніхто не виставляв.
#:
#: 🔴 Дефолт `user`, і це **протилежно** сусідній `plan` (`paid`), рівно з тієї
#: ж причини, з якої дефолт колишньої `is_admin` був `false`: полиця —
#: fail-**open** (не змінити нічого = лишити людині її ліміти), роль —
#: fail-**closed** (не змінити нічого = не видати нікому прав). Помилка в
#: полиці коштує людині фільтрів; помилка в ролі коштує сервісу.
DEFAULT_ROLE: Role = Role.USER

#: Усі ролі — для місць, яким потрібен перелік, а не одне значення.
ROLES: tuple[Role, ...] = tuple(Role)

#: Ролі, які пускають до адмінських метрик і модерації. Множина, а не
#: порівняння `>=`: `StrEnum` упорядкований лексикографічно, і `"user" >
#: "superadmin"` — правда, тобто будь-яке порівняння роллю як рядком дало б
#: тихо неправильний дозвіл. Перелік явний і читається як факт.
MODERATOR_ROLES: frozenset[Role] = frozenset({Role.MODERATOR, Role.SUPERADMIN})

#: Ролі з повними правами. Одна — але константа все одно є, щоб перевірка в
#: `deps.py` виглядала так само, як сусідня, і не спокушала писати `==`.
SUPERADMIN_ROLES: frozenset[Role] = frozenset({Role.SUPERADMIN})

if TYPE_CHECKING:
    from app.models.email_address import EmailAddress
    from app.models.filter import Filter
    from app.models.listing_watch import ListingWatch
    from app.models.notification import Notification
    from app.models.notification_channel import NotificationChannel
    from app.models.telegram_account import TelegramAccount
    from app.models.user_mfa import UserRecoveryCode, UserTotp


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
    #: 🪦 Історична колонка. **Читати її код більше не має права** — джерело
    #: правди про права одне, і це `role` нижче.
    #:
    #: Лишена в БД навмисно, і рівно з однієї причини: щоб `downgrade` міграції
    #: `d2b7f4e93a15` мав куди повернути права. Видалити її в тій самій задачі,
    #: яка вводить `role`, означало б зробити відкат незворотним — після
    #: `alembic downgrade` не лишилося б жодного сліду про те, хто був
    #: адміністратором. Прибирає її окрема, пізніша міграція, коли ролі
    #: відпрацюють у проді й відкат перестане бути реалістичним сценарієм.
    #:
    #: Значення в ній із моменту введення `role` **застигле**: застосунок туди
    #: не пише. Тому й нема синхронізації двох полів — два джерела правди про
    #: права розійшлися б, і розійшлися б тихо.
    legacy_is_admin: Mapped[bool] = mapped_column(
        "is_admin", Boolean, server_default="false", nullable=False
    )
    #: Роль в адмініструванні сервісу: `user`, `moderator` чи `superadmin`
    #: (словник — `Role`). Єдине джерело правди про підвищені права.
    #:
    #: 🔴 `String(16)` із `server_default='user'`, а не `pg_enum`, — **за
    #: зразком сусідньої `plan`** і з тієї ж причини, що записана в її
    #: докстрінгу: нативний enum у цьому проєкті тримають для **станів
    #: сутності** (`watch_status`, `notification_type`), де перехід між
    #: значеннями і є логікою. Роль же — словник, і четверта роль (скажімо,
    #: `support`) не має коштувати міграції типу з усією ціною `DROP VALUE`.
    #: За словником стежить рівень застосунку.
    #:
    #: ⚠️ **Але тлумачення невідомого значення тут протилежне до полиці.** У
    #: полиці невідома назва fail-**open**: `PlanLimits.resolve()` віддає
    #: `paid`, бо помилка в колонці не має відбирати в людини фільтри. У ролі
    #: — fail-**closed**: значення, якого немає в `Role`, не дає жодних
    #: підвищених прав (див. `app/api/deps.py`). Різниця в ціні помилки:
    #: зіпсована полиця коштує людині фільтрів, зіпсована роль коштувала б
    #: сервісу — рядок-одрук у базі не має відкривати адмінку.
    #:
    #: Дефолт `user` — з тієї ж логіки: fail-closed, після міграції прав ні в
    #: кого немає, крім тих, у кого стояв `is_admin = true` (див. `DEFAULT_ROLE`).
    role: Mapped[str] = mapped_column(String(16), server_default=DEFAULT_ROLE.value, nullable=False)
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

    #: Секрет TOTP: нуль або один рядок. `uselist=False` — 1:1 (`UNIQUE` на
    #: `user_totp.user_id`).
    #:
    #: ⚠️ **Ліниве, як і решта зв'язків тут, і це принципово.** `users` читається
    #: практично кожним запитом (`AuthService.get_active_user`), а секрет
    #: потрібен рівно двом сценаріям — другому кроку входу й маршрутам
    #: `/me/mfa`. Жадібне завантаження тягло б таємницю в пам'ять на кожен
    #: запит до API. Стан «чи увімкнена 2FA» читає `MfaService` окремим
    #: запитом саме тому, що зв'язок сюди не розгортається.
    totp: Mapped[UserTotp | None] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True, uselist=False
    )
    #: Коди відновлення. Каскад той самий, що в решти: акаунта немає — немає й
    #: другого фактора до нього.
    recovery_codes: Mapped[list[UserRecoveryCode]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def is_admin(self) -> bool:
        """Чи має людина повні адмінські права — тобто чи вона `superadmin`.

        **Похідне від `role`, а не колонка.** Раніше це була колонка, і поки
        вона нею лишалася, існувало два місця, які могли розповідати про права
        різне. Тепер джерело правди одне: змінили роль — змінилося й це. Кожна
        спроба присвоїти `user.is_admin = …` тепер падає на місці
        (`AttributeError`), а не роз'їжджається з роллю мовчки.

        Ім'я лишилося тим самим навмисно: воно вже стоїть у схемі профілю
        (`UserRead.is_admin`, `GET /me`) і в фронтенді, а перейменування поля
        відповіді — зміна контракту, якій у цій задачі нема причини бути.
        Значення теж не змінилося: `is_admin = true` до міграції й
        `role == superadmin` після неї — це той самий набір людей.
        """
        return self.role == Role.SUPERADMIN

    @property
    def is_moderator(self) -> bool:
        """Чи має людина хоча б модераторські права (модератор або суперадмін).

        Парна до `is_admin` і потрібна з тієї ж причини: щоб місця, які лише
        **питають** про рівень доступу (профіль, інтерфейс), не тлумачили
        рядок ролі кожне по-своєму. Гейтом ця властивість не є — гейти живуть
        у залежностях `app/api/deps.py` і читають ті самі константи.
        """
        return self.role in MODERATOR_ROLES

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r}>"
