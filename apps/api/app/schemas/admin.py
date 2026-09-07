"""Контракт адмінських маршрутів по користувачах: перелік, картка, журнал.

🔴 **Жодна схема тут не перевикористовує `UserRead`, і це головне рішення
модуля.** Спокуса очевидна — поля майже ті самі, — але `UserRead` описує
відповідь на `GET /me`, тобто **власний** профіль. Щойно адмінський маршрут
почав би віддавати її, будь-яке майбутнє поле, додане заради кабінету
(підказка, чернетка, нехай навіть лічильник непрочитаного), автоматично
поїхало б і в адмінку — без жодного рішення про те, чи має підтримка це
бачити. Окремий тип робить це рішення **обов'язковим**: щоб показати
адміністраторові нове поле, його треба сюди дописати руками.

Зворотний бік того самого: `password_hash`, токени підтвердження пошти,
TOTP-секрет і хеші кодів відновлення сюди не потрапляють **структурно**, а не
за домовленістю. Схема перелічує поля явно (`from_attributes` тут ніде не
рятує від зайвого — рятує саме перелік), а сервіс за нею навіть не вибирає
цих колонок з бази (`app/services/user_admin.py`). Два рубежі, і тест
шукає ці рядки в серіалізованій відповіді
(`tests/test_admin_users.py::test_admin_payloads_never_leak_secrets`).

🔴 **Другий наскрізний принцип — жодного вмісту.** Ні назв фільтрів, ні
пошукових запитів, ні заголовків оголошень: тільки числа й метадані. Модератор
має бачити, **скільки** в людини фільтрів і яке навантаження вона створює, і
не має бачити, **що саме** вона шукає. Перегляд вмісту — окрема дія, яка в
моделі доступу вже передбачена (`AdminAction.USER_CONTENT_VIEWED` вимагає
причини) і в цій хвилі маршруту не має.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final, get_args

from pydantic import BaseModel, ConfigDict, Field

from app.models.admin_audit_log import AdminAuditLog
from app.models.enums import AdminAction
from app.models.user import User
from app.schemas.user import UserPlan, UserRole
from app.services.user_admin import (
    UserAggregates,
    UserCardExtras,
    UserLoad,
)

#: Стеля довжини причини — та сама, що в `PlanAssignment.reason` і в колонці
#: `admin_audit_log.reason` (`String(500)`). Три однакових числа в трьох місцях
#: розійшлися б, тому тут воно одне й імпортовне.
REASON_MAX_LENGTH: Final = 500


class UserLoadRead(BaseModel):
    """Навантаження акаунта за добу — те, чим він коштує нам і OLX."""

    poll_runs: int = Field(
        description=(
            "Скільки проходів опитування зроблено за фільтрами цієї людини за останню добу."
        ),
        examples=[288],
    )
    olx_requests: int = Field(
        description=(
            "Скільки HTTP-запитів до OLX ці проходи коштували. **Головне число "
            "цієї картки**: саме воно, а не кількість фільтрів, показує, хто з'їдає "
            "спільну квоту до чужого API — фільтр з широким запитом гортає десятки "
            "сторінок за прохід, а вузький одну."
        ),
        examples=[1440],
    )

    @classmethod
    def from_load(cls, load: UserLoad) -> UserLoadRead:
        return cls(poll_runs=load.poll_runs, olx_requests=load.olx_requests)


class UserAggregatesRead(BaseModel):
    """Числа по акаунту. Однакові в переліку й у картці — рахує їх один код."""

    active_filters: int = Field(
        description="Скільки в людини **увімкнених** фільтрів.", examples=[3]
    )
    active_watches: int = Field(
        description=(
            "Скільки живих стежень за окремими оголошеннями. Стеження в стані "
            "`deleted` сюди не входять: воркер за ними більше не ходить ніколи, "
            "тож навантаження вони не створюють."
        ),
        examples=[7],
    )
    listings_in_progress: int = Field(
        description=(
            "Скільки **різних живих** оголошень зараз знайдено увімкненими фільтрами "
            "цієї людини — це і є «що в неї відкрито» в безпечному вигляді. Зняті й "
            "заархівовані не рахуються, інакше число росло б назавжди."
        ),
        examples=[128],
    )
    notifications_last_day: int = Field(
        description="Скільки сповіщень створено для цієї людини за останню добу.",
        examples=[42],
    )
    load: UserLoadRead = Field(description="Створене навантаження за останню добу.")

    @classmethod
    def from_aggregates(cls, aggregates: UserAggregates) -> UserAggregatesRead:
        return cls(
            active_filters=aggregates.active_filters,
            active_watches=aggregates.active_watches,
            listings_in_progress=aggregates.listings_in_progress,
            notifications_last_day=aggregates.notifications_last_day,
            load=UserLoadRead.from_load(aggregates.load),
        )


class AdminUserRead(BaseModel):
    """Рядок переліку: метадані акаунта плюс агрегати. Без вмісту й без секретів.

    Поля перелічені явно й навмисно не збігаються з `UserRead`: там профіль для
    самої людини, тут — картка для підтримки. Спільне в них лише те, що обидві
    описують того самого користувача; призначення різні, тому й типи різні.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор акаунта.", examples=[42])
    email: str = Field(
        description=(
            "Пошта акаунта. Це персональні дані, і саме тому перегляд переліку "
            "доступний лише ролям `moderator` і `superadmin` — а не тому, що тут "
            "є щось іще."
        ),
        examples=["user@example.com"],
    )
    role: UserRole = Field(description="Роль у сервісі.", examples=["user"])
    plan: UserPlan = Field(description="Полиця.", examples=["paid"])
    is_active: bool = Field(
        description=(
            "`false` — акаунт **заблокований**: увійти не може і його фільтри не "
            "опитуються. Знімається через `POST /admin/users/{id}/unblock`."
        ),
        examples=[True],
    )
    is_deleted: bool = Field(
        description=(
            "Чи видалив людина акаунт сама (`deleted_at`). **Не те саме, що "
            "блокування**: це її рішення, зворотне входом протягом двох тижнів, а "
            "`is_active = false` — наше й безстрокове. Стани співіснують."
        ),
        examples=[False],
    )
    email_verified: bool = Field(description="Чи підтверджено пошту акаунта.", examples=[True])
    created_at: datetime = Field(description="Коли зареєструвався.")
    aggregates: UserAggregatesRead = Field(description="Числа по акаунту.")

    @classmethod
    def from_user(cls, user: User, aggregates: UserAggregates) -> AdminUserRead:
        """Зібрати рядок вручну — щоб зайве поле моделі не поїхало у відповідь.

        `model_validate(user)` тут не використовується свідомо, попри
        `from_attributes`. Автоматичне зчитування атрибутів означало б, що
        достатньо додати в схему поле з іменем колонки — і воно поїде клієнту;
        явний конструктор робить кожне поле рішенням. Це та сама причина, з якої
        `UserRead.from_user()` теж написаний руками, тільки там вона технічна
        (обчислені ліміти), а тут — про приватність.
        """
        return cls(
            id=user.id,
            email=user.email,
            role=cast_role(user.role),
            plan=cast_plan(user.plan),
            is_active=user.is_active,
            is_deleted=user.is_deleted,
            email_verified=user.is_email_verified,
            created_at=user.created_at,
            aggregates=UserAggregatesRead.from_aggregates(aggregates),
        )


class AdminUserCard(AdminUserRead):
    """Картка одного акаунта: те саме, що в переліку, плюс подробиці.

    Успадкування, а не окремий тип: клієнт, який уміє малювати рядок переліку,
    має малювати й картку тими самими полями, і розбіжність між ними була б
    помилкою, а не свободою. Різниця рівно в трьох полях, яких у переліку немає
    навмисно — вони коштували б по запиту на сторінку заради даних, які в
    списку нема куди подіти.
    """

    email_verified_at: datetime | None = Field(
        default=None,
        description="Коли підтвердив пошту; `null` — ще не підтвердив.",
    )
    mfa_enabled: bool = Field(
        description=(
            "Чи увімкнено двофакторну автентифікацію (`user_totp.confirmed_at`). "
            "**Тільки прапорець**: ні секрета, ні кодів відновлення, ні їх хешів "
            "адміністраторові не показують — вони не виїжджають з бази взагалі."
        ),
        examples=[False],
    )
    active_channels: int = Field(
        description=(
            "Скільки в людини увімкнених каналів сповіщень. Без конфігурації: у ній "
            "лежать чужі адреси й секрети вебхуків. Число відповідає на «чому вона "
            "не отримує сповіщень» і на це питання достатнє."
        ),
        examples=[2],
    )

    @classmethod
    def from_user_card(
        cls, user: User, aggregates: UserAggregates, extras: UserCardExtras
    ) -> AdminUserCard:
        return cls(
            id=user.id,
            email=user.email,
            role=cast_role(user.role),
            plan=cast_plan(user.plan),
            is_active=user.is_active,
            is_deleted=user.is_deleted,
            email_verified=user.is_email_verified,
            created_at=user.created_at,
            aggregates=UserAggregatesRead.from_aggregates(aggregates),
            email_verified_at=user.email_verified_at,
            mfa_enabled=extras.mfa_enabled,
            active_channels=extras.active_channels,
        )


class AdminUserPage(BaseModel):
    """Сторінка переліку. Конверт із `total` — наскрізна конвенція проєкту."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"items": [], "total": 0, "limit": 20, "offset": 0, "has_more": False}]
        }
    )

    items: list[AdminUserRead] = Field(description="Акаунти, найновіші згори.")
    total: int = Field(description="Скільки всього акаунтів підходить під фільтри.", examples=[137])
    limit: int = Field(description="Скільки просили.", examples=[20])
    offset: int = Field(description="Скільки пропустили.", examples=[0])
    has_more: bool = Field(description="Чи є ще рядки далі.", examples=[True])


class BlockRequest(BaseModel):
    """Тіло блокування: причина, і вона **обов'язкова**.

    🔴 На відміну від `PlanAssignment.reason`, тут `str`, а не `str | None`, і
    `min_length=1`. Вимога не нова — сервіс журналу відмовляє на порожній
    причині для `user_blocked` (`REASON_REQUIRED` в
    `app/services/admin_audit.py`), — але відмовляти має **схема**: інакше
    422 приходив би з тіла маршруту після того, як `is_active` вже змінено в
    сесії, тобто на відкат замість валідації. Дешевша перевірка йде першою.

    `min_length=1` при цьому не ловить причину з самих пробілів — її зріже
    `_clean_reason()` у сервісі, і 422 все одно прийде. Дублювати `strip()` у
    схемі означало б завести другу нормалізацію, яка колись розійдеться з
    першою; сервіс лишається останнім рубежем, а схема — першим.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description=(
            "Навіщо блокуємо. **Обов'язкова**: запис у журналі без причини не "
            "відповідає на єдине питання, заради якого його колись прочитають — "
            "зокрема людина, якої це блокування стосується."
        ),
        examples=["Спам у зверненнях до підтримки, звернення #1841"],
    )


class UnblockRequest(BaseModel):
    """Тіло розблокування: причина необов'язкова.

    Асиметрія навмисна й повторює перелік `REASON_REQUIRED`
    (`app/services/admin_audit.py`): `user_unblocked` там немає. Блокування
    відбирає доступ і мусить бути пояснене; розблокування **повертає стан за
    замовчуванням**, і вимагати пояснення там, де його нема з чого писати, —
    найкоротший шлях до причин виду «.» у кожному рядку журналу.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(
        default=None,
        max_length=REASON_MAX_LENGTH,
        description="Навіщо знімаємо блокування. Потрапляє в журнал; необов'язкова.",
        examples=["Помилка модератора, підтверджено у зверненні #1902"],
    )


class RoleAssignment(BaseModel):
    """Тіло видачі ролі: сама роль і **обов'язкова** причина.

    Форма навмисно та сама, що в `PlanAssignment` (конверт із двох полів,
    `extra="forbid"`), і відрізняється рівно обов'язковістю причини — з тієї ж
    підстави, що в `BlockRequest`: `role_changed` є в переліку
    `REASON_REQUIRED`. Тип поля — спільний `UserRole`, а не власний перелік
    назв: другий словник ролей розійшовся б із моделлю мовчки, і маршрут почав
    би приймати роль, якої немає, або відмовляти в тій, яка є.
    """

    model_config = ConfigDict(extra="forbid")

    role: UserRole = Field(
        description=(
            "Роль, яку виставити. Значення ті самі, що в полі `role` профілю. "
            "Виставлення тієї самої ролі вдруге — успіх: маршрут описує бажаний "
            "стан, а не перехід."
        ),
        examples=["moderator"],
    )
    reason: str = Field(
        min_length=1,
        max_length=REASON_MAX_LENGTH,
        description=(
            "Навіщо міняємо роль. **Обов'язкова**: видача прав — дія, яку читають "
            "у зворотному порядку («хто зробив цю людину модератором і навіщо»), і "
            "порожній рядок на це не відповідає."
        ),
        examples=["Нова людина в підтримці, погоджено з власником"],
    )


class AdminAuditRead(BaseModel):
    """Один рядок журналу адміністративних дій.

    Пошта діяча й цілі беруться **з рядка журналу**, а не через зв'язок з
    `users`: обидва FK у таблиці — `ON DELETE SET NULL`, і копії знімаються в
    мить дії саме для того, щоб запис пережив видалення акаунта
    (`app/models/admin_audit_log.py`). Читати їх через `JOIN` означало б, що
    історія порожніє разом із людьми, про яких вона й ведеться.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Ідентифікатор запису.", examples=[912])
    action: AdminAction = Field(description="Що саме сталося.", examples=["user_blocked"])
    created_at: datetime = Field(description="Коли.")
    actor_id: int | None = Field(
        default=None,
        description="Хто зробив; `null` — акаунт діяча вже видалено.",
        examples=[7],
    )
    actor_email: str = Field(description="Пошта діяча на момент дії.", examples=["ops@example.com"])
    actor_role: str = Field(description="Роль діяча на момент дії.", examples=["superadmin"])
    target_user_id: int | None = Field(
        default=None,
        description="Над ким; `null` — акаунт цілі вже видалено або дія не про людину.",
        examples=[42],
    )
    target_user_email: str | None = Field(
        default=None, description="Пошта цілі на момент дії.", examples=["user@example.com"]
    )
    reason: str | None = Field(
        default=None,
        description="Причина. `null` буває лише в дій, які її не вимагають.",
        examples=["Спам у зверненнях"],
    )
    details: dict[str, object] | None = Field(
        default=None,
        description=(
            'Подробиці дії — стара й нова величина. Наприклад `{"from": "user", '
            '"to": "moderator"}`. Вмісту чужих даних тут не буває.'
        ),
        examples=[{"from": "user", "to": "moderator"}],
    )
    ip: str | None = Field(
        default=None,
        description="Адреса, з якої прийшов запит; `null` — дію зробили не через HTTP.",
        examples=["203.0.113.10"],
    )

    @classmethod
    def from_row(cls, row: AdminAuditLog) -> AdminAuditRead:
        return cls.model_validate(row)


class AdminAuditPage(BaseModel):
    """Сторінка журналу. Той самий конверт, що й скрізь.

    ⚠️ **`total` тут немає, і це не пропуск.** Журнал росте роками, а
    `SELECT count(*)` по ньому — це прохід по всій таблиці на кожне гортання;
    сторінка списку користувачів собі таке дозволяє (`users` на порядки
    менша), а журнал — ні. Клієнтові вистачає `has_more`, щоб намалювати
    «далі», і саме тому воно тут є, а `total` немає.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"items": [], "limit": 50, "offset": 0, "has_more": False}]}
    )

    items: list[AdminAuditRead] = Field(description="Записи, найсвіжіші згори.")
    limit: int = Field(description="Скільки просили.", examples=[50])
    offset: int = Field(description="Скільки пропустили.", examples=[0])
    has_more: bool = Field(description="Чи є ще записи далі.", examples=[True])


#: Допустимі значення читаються **з самих літералів**, а не переписуються
#: поруч. Третій список назв ролей у проєкті (після `Role` і `UserRole`) — це
#: рівно той клас помилки, якого вся місія уникає: він розійшовся б із рештою
#: мовчки й перетворив би нову роль на «невідому» у відповіді адмінки.
_KNOWN_ROLES: Final[frozenset[str]] = frozenset(get_args(UserRole))
_KNOWN_PLANS: Final[frozenset[str]] = frozenset(get_args(UserPlan))


def cast_role(value: str) -> UserRole:
    """Рядок з колонки → літерал ролі, з fail-closed на невідоме значення.

    🔴 Колонка `users.role` — це `String(16)`, а не enum БД, тож у ній
    **може** лежати значення, якого в `Role` немає (одрук у міграції, ручний
    `UPDATE`). Голий `cast()`, як у `UserRead.from_user()`, протягнув би його у
    відповідь — і картка користувача перестала б відкриватися рівно тоді, коли
    її й треба відкрити, щоб цю поламану роль побачити.

    Тому невідоме значення показується як `user`: та сама доктрина fail-closed,
    що в `app/api/deps.py` («невідома роль не дає прав»), тільки для читання.
    Адміністратор бачить найменші можливі права, а не виняток на серіалізації.
    """
    return value if value in _KNOWN_ROLES else "user"  # type: ignore[return-value]


def cast_plan(value: str) -> UserPlan:
    """Те саме для полиці — але fail-**open**, як і скрізь у проєкті.

    Дзеркало `cast_role()` з протилежним дефолтом, і різниця та сама, що між
    `DEFAULT_ROLE` і `DEFAULT_PLAN` у `app/models/user.py`: помилка в ролі
    коштує сервісу, помилка в полиці коштує людині кількох фільтрів. Тут це до
    того ж лише показ — `PlanLimits.resolve()` усе одно вирішує сам.
    """
    return value if value in _KNOWN_PLANS else "paid"  # type: ignore[return-value]
