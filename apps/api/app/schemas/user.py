"""Схеми користувача."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.user import DEFAULT_LIST_VIEW, DEFAULT_PLAN, DEFAULT_ROLE

if TYPE_CHECKING:
    from app.models.user import User

#: Вигляд списку оголошень: рядками чи плиткою.
#:
#: `Literal`, а не `enum` у БД: значень два, вони суто про інтерфейс, і
#: додавання третього не має коштувати міграції типу в PostgreSQL. Колонка —
#: звичайний `String(16)`, а стежить за словником цей тип: невідоме значення
#: відсіює FastAPI на вході (`422`), тож у базу воно не потрапляє.
#:
#: Дублювати літерали з `LIST_VIEWS` доводиться тому, що `Literal` вимагає
#: констант на місці — розгорнути кортеж у нього не можна. Щоб копія не
#: розійшлася з оригіналом мовчки, її стереже тест
#: (`tests/test_user_preferences.py::test_list_views_match_model`).
ListView = Literal["list", "grid"]

#: Полиця користувача: `free` чи `paid`.
#:
#: `Literal` з тих самих міркувань, що й `ListView`: колонка — звичайний
#: `String(16)`, а словник стереже цей тип. Літерали доводиться дублювати з
#: `Plan` (`Literal` вимагає констант на місці), тож копію стереже тест
#: (`tests/test_plans.py::test_plan_literal_matches_model`).
#:
#: Тип і читається назовні (`UserRead.plan`, `PlanRead.name`), і **приймається
#: на вхід** — у тілі `POST /admin/users/{user_id}/plan` (`PlanAssignment` у
#: `app/schemas/plan.py`). Саме тому він один на всі три місця: другий перелік
#: назв полиць розійшовся б із цим мовчки, і маршрут почав би приймати назву,
#: якої модель не знає.
UserPlan = Literal["free", "paid"]

#: Роль в адмініструванні сервісу: `user`, `moderator` чи `superadmin`.
#:
#: `Literal` з тих самих міркувань, що й `ListView` та `UserPlan`: колонка —
#: звичайний `String(16)`, а словник стереже цей тип. Літерали доводиться
#: дублювати з `Role` (`Literal` вимагає констант на місці), тож копію стереже
#: тест (`tests/test_roles.py::test_role_literal_matches_model`).
#:
#: 🔴 **Тепер і на вхід теж.** Попередня редакція цього коментаря казала
#: «тільки на читання», і це було правдою рівно доти, доки не існувало
#: маршруту видачі ролей. Хвиля 3 його привезла (`RoleAssignment` в
#: `app/schemas/admin.py`, `POST /admin/users/{id}/role`), тож тип працює так
#: само, як `UserPlan`: віддається в `GET /me` і приймається в тілі
#: адмінського запиту. Другого переліку назв заради входу навмисно не
#: заводили — саме він розійшовся б із моделлю мовчки.
UserRole = Literal["user", "moderator", "superadmin"]


class UserRead(BaseModel):
    """Профіль користувача.

    `password_hash` тут немає і не з'явиться: схема перелічує поля явно, тож
    додавання колонки в модель нічого не «протече» назовні автоматично.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Внутрішній ідентифікатор", examples=[42])
    email: EmailStr = Field(
        description="Email у нормалізованому вигляді", examples=["me@example.com"]
    )
    is_active: bool = Field(
        description="Деактивований користувач лишається в БД, але не логіниться",
        examples=[True],
    )
    is_admin: bool = Field(
        default=False,
        description=(
            "Чи має **ця людина** повні адміністративні права в сервісі. Обчислюється "
            "з колонки `users.role`: `true` рівно для ролі `superadmin`. Ролі поки що "
            "виставляють лише скриптом на сервері (`scripts/grant_role.py`) — "
            "ендпоінта, що їх видає, ще немає.\n\n"
            "⚠️ Модератор бачить тут `false`: поле відповідає на питання «чи все "
            "дозволено», а не «чи є хоч якісь підвищені права». Окремого поля під "
            "проміжну роль немає навмисно — з'явиться разом з інтерфейсом, якому воно "
            "знадобиться.\n\n"
            "⚠️ Це **підказка для інтерфейсу**, а не дозвіл: поле каже, чи є сенс "
            "малювати адмінський розділ, і більше нічого. Жодна дія не стає "
            "дозволеною від того, що тут `true` — кожен адміністративний маршрут "
            "перевіряє ознаку сам, на сервері (`AdminUser` у `app/api/deps.py`), і "
            "відповідає `403 admin_required` незалежно від того, що показав клієнт."
        ),
        examples=[False],
    )
    role: UserRole = Field(
        default=DEFAULT_ROLE.value,
        description=(
            "Роль **цієї людини** в адмініструванні сервісу: `user` — звичайний "
            "користувач, `moderator` — метрики плюс блокування, `superadmin` — усе "
            "разом зі зміною тарифів і видачею ролей. Виставляються ролі поки що лише "
            "скриптом на сервері (`scripts/grant_role.py`).\n\n"
            "🔴 **Це розгорнута відповідь на те саме питання, на яке `is_admin` "
            "відповідає одним бітом**, і в модератора вони розходяться: тут "
            "`moderator`, а там `false`. Обидва поля лишаються навмисно — `is_admin` "
            "уже в контракті й має споживачів, а тлумачити «чи є хоч якісь підвищені "
            "права» через нього не можна взагалі.\n\n"
            "⚠️ Це **підказка для інтерфейсу**, а не дозвіл — рівно як `is_admin`: "
            "поле каже, чи є сенс малювати адмінський розділ. Кожен адміністративний "
            "маршрут перевіряє роль сам (`ModeratorUser` / `SuperadminUser` у "
            "`app/api/deps.py`) і відповідає `403 admin_required` незалежно від того, "
            "що показав клієнт. Понад роль ті ж залежності вимагають ще й увімкненої "
            "2FA, тож `moderator` тут не означає, що адмінка відкриється просто зараз."
        ),
        examples=["user"],
    )
    email_verified_at: datetime | None = Field(
        default=None,
        description=(
            "Коли підтверджено пошту акаунта (UTC). `null` — не підтверджено, і тоді "
            "**створення** нового (фільтр, канал) відповідає `403 email_not_verified`. "
            "Читати, редагувати й видаляти наявне можна й так. Лист замовляється в "
            "`POST /me/email/verification`."
        ),
        examples=["2026-08-20T09:41:03.114000Z"],
    )
    list_view: ListView = Field(
        default=DEFAULT_LIST_VIEW,
        description=(
            "Яким виглядом показувати списки оголошень: `list` — рядками, `grid` — "
            "плиткою. Змінюється в `PATCH /me/preferences`."
        ),
        examples=["grid"],
    )
    plan: UserPlan = Field(
        default=DEFAULT_PLAN.value,
        description=(
            "Тариф: `free` — 3 фільтри, 3 стеження, перевірка не частіше ніж раз на "
            "6 годин і без вебхука; `paid` — 10 фільтрів, 20 стежень, 3 хвилини і "
            "вебхук. Змінює його **адміністратор** "
            "(`POST /admin/users/{user_id}/plan`) — самостійно, з кабінету, тариф не "
            "міняється: оплати в сервісі ще немає. Самі числа — в полях нижче, і брати "
            "їх треба звідти, а не тлумачити назву тарифу на клієнті."
        ),
        examples=["paid"],
    )
    max_active_filters: int = Field(
        description=(
            "Скільки фільтрів **цій людині** дозволено тримати увімкненими одночасно. "
            "Вимкнені не рахуються. Перевищення — `409 active_filter_limit_reached`."
        ),
        examples=[10],
    )
    max_active_watches: int = Field(
        description=(
            "Скільки стежень за окремими оголошеннями **цій людині** дозволено тримати "
            "увімкненими одночасно. Призупинені не рахуються. Перевищення — "
            "`409 watch_limit_reached`, і воно ж на ввімкнення призупиненого."
        ),
        examples=[20],
    )
    min_check_interval_seconds: int = Field(
        description=(
            "Найчастіше, як **ця людина** може перевіряти фільтр, секунди. Менше — "
            "`422` по полю `check_interval_seconds`."
        ),
        examples=[180],
    )
    webhook_allowed: bool = Field(
        description=(
            "Чи дає тариф **цієї людини** канал «вебхук». `false` — `POST "
            "/channels/webhook` відповість `403 webhook_requires_paid_plan`; клієнту "
            "варто показати межу тарифу **до** спроби, а не після відмови.\n\n"
            "⚠️ Прапорець про **створення й ввімкнення**, а не про доставку: у людини "
            "з `false` цілком може бути живий вебхук, налаштований раніше, і він "
            "продовжує отримувати сповіщення. Список каналів (`GET /channels`) — "
            "правда про те, що є; це поле — правда про те, що можна завести."
        ),
        examples=[True],
    )
    created_at: datetime = Field(
        description="Коли зареєструвався (UTC)", examples=["2026-08-13T18:24:11.482913Z"]
    )

    @classmethod
    def from_user(cls, user: User) -> UserRead:
        """Профіль разом із числами полиці.

        🔴 Обов'язковий шлях побудови `UserRead`: `model_validate(user)` тут не
        спрацює — `max_active_filters`, `max_active_watches`,
        `min_check_interval_seconds` і `webhook_allowed` не є колонками, вони
        **обчислюються** з `plan` (`PlanLimits.resolve()`), і модель їх не має.

        Числа лежать у профілі, а не в окремому `GET /me/limits`, з тієї ж
        причини, з якої `plan` лежить тут: клієнт і так тягне профіль на
        старті, а другий запит заради двох цілих був би зайвим кругом. І це
        єдине місце, де людина дізнається правду про свою полицю **до** того,
        як упреться в неї помилкою: OpenAPI-опис статичний і мусить описувати
        обидві полиці, бо не знає, хто його читає.
        """
        # Імпорт усередині функції, а не вгорі модуля, і це не недбалість.
        # `app.schemas` імпортують з `app.models`, і не навпаки — а звичайний
        # `from app.services.plans import …` тягне за собою `app/services/
        # __init__.py`, тобто **весь** пакет сервісів, який сам імпортує
        # `app.core.errors` → `app.olx` → `app.schemas`. Виходить цикл, і
        # падає він не тут, а в `conftest`, з повідомленням про `APIError`.
        # `PlanLimits` — чистий розбір «полиця → два числа» без БД, тож
        # відкласти його імпорт до виклику дешевше, ніж дублювати числа полиць.
        from app.services.plans import PlanLimits

        limits = PlanLimits.resolve(user.plan)
        return cls(
            id=user.id,
            email=user.email,
            is_active=user.is_active,
            is_admin=user.is_admin,
            role=cast(UserRole, user.role),
            email_verified_at=user.email_verified_at,
            list_view=cast(ListView, user.list_view),
            plan=cast(UserPlan, user.plan),
            max_active_filters=limits.max_active_filters,
            max_active_watches=limits.max_active_watches,
            min_check_interval_seconds=limits.min_check_interval_seconds,
            webhook_allowed=limits.webhook_allowed,
            created_at=user.created_at,
        )


class UserPreferencesUpdate(BaseModel):
    """Що саме міняємо в налаштуваннях інтерфейсу.

    Поля необов'язкові: `PATCH` міняє те, що передали, і не чіпає решти. Зараз
    налаштування одне, і схема виглядає надлишковою — але саме вона робить
    додавання другого зміною на один рядок, а не новим ендпоінтом.
    """

    model_config = ConfigDict(extra="forbid")

    list_view: ListView | None = Field(
        default=None,
        description="Новий вигляд списку. `null` або відсутнє поле — не міняти.",
        examples=["grid"],
    )
