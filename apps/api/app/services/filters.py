"""CRUD фільтрів.

Головне правило модуля: **жоден метод не приймає просто `filter_id`** — лише
пару `(user_id, filter_id)`. Власник входить у `WHERE` кожного запиту, а не
перевіряється окремим `if` після вибірки: забути умову в `WHERE` помітно одразу
(тест червоний), а забути перевірку після — ні.

Чужий фільтр дає **404, а не 403**: 403 підтверджує, що об'єкт існує, і дозволяє
перебором дізнатися, скільки фільтрів у сусіда.

**Обидва ліміти фільтра — потарифні** й читаються з полиці власника
(`PlanLimits.resolve()`, `app/services/plans.py`), а не з глобальних
`settings`. Полицю сервіс дістає сам, за `user_id` (`_limits_for()`), і саме
тому правило «жоден метод не приймає просто `filter_id`» лишилося цілим: у
сигнатурах як був `user_id: int`, так і лишився, а виклики — від маршрутів до
воркера — не змінилися жодним.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ErrorDetail, NotFoundError, ValidationError
from app.models import Filter, User
from app.models.user import DEFAULT_PLAN
from app.schemas.filter import FilterCreate, FilterUpdate, dump_params
from app.services.plans import PlanLimits

logger = logging.getLogger(__name__)


class FilterNotFoundError(NotFoundError):
    """Фільтра немає — або він чужий. Ззовні ці випадки нерозрізненні."""

    code = "filter_not_found"
    message = "Фільтр не знайдено"


class ActiveFilterLimitError(ConflictError):
    """Вичерпано ліміт одночасно активних фільтрів.

    Число в тексті — **ліміт цієї людини**, а не глобальний: полиця
    (`PlanLimits`) для кожного своя, і повідомлення, яке казало б «10» тому,
    кому дозволено 3, було б гіршим за відсутність повідомлення.
    """

    code = "active_filter_limit_reached"

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"Досягнуто ліміт активних фільтрів ({limit}). "
            "Вимкни або видали якийсь інший, щоб додати новий."
        )


class CheckIntervalTooShortError(ValidationError):
    """Періодичність перевірки частіша, ніж дозволяє полиця користувача.

    ⚠️ **Чому перевірка тут, а не в схемі.** У `CheckInterval`
    (`app/schemas/filter.py`) поріг заданий як `ge=` — а це аргумент `Field`,
    обчислений **один раз на імпорті модуля**, тобто спільний для всіх і
    сліпий до того, чий саме запит валідується. Потарифним його зробити
    неможливо в принципі: `ge=` не бачить користувача. Тому в схемі лишилася
    **стеля платної полиці** (грубий захист «менше за глобальний мінімум не
    приймаємо ні в кого й ніколи»), а полиця підтягує поріг угору вже тут — у
    єдиному місці, де власник запиту відомий.

    Форма помилки навмисно та сама, що й у решти валідації фільтра
    (`FilterValueValidator.check_on_save`): 422, код `validation_error` і
    `details` з прив'язкою до поля. Для фронтенду це та сама відповідь, що й
    від Pydantic, тільки з числом **цієї** людини.
    """

    def __init__(self, minimum: int) -> None:
        super().__init__(
            f"На вашому тарифі перевірка не частіше ніж раз на {minimum} с.",
            details=[
                ErrorDetail(
                    field="check_interval_seconds",
                    message=f"Мінімум {minimum} секунд",
                )
            ],
        )


class FilterService:
    """Фільтри в межах одного користувача."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: int) -> list[Filter]:
        """Усі фільтри користувача, найновіші згори."""
        result = await self._session.scalars(
            select(Filter)
            .where(Filter.user_id == user_id)
            # id як другий ключ: усі фільтри, створені в одній транзакції,
            # мають однаковий created_at (`now()` — час початку транзакції).
            .order_by(Filter.created_at.desc(), Filter.id.desc())
        )
        return list(result)

    async def get_owned(self, user_id: int, filter_id: int) -> Filter:
        """Один фільтр користувача. Чужий або неіснуючий → `FilterNotFoundError`."""
        instance = await self._session.scalar(
            select(Filter).where(Filter.id == filter_id, Filter.user_id == user_id)
        )
        if instance is None:
            raise FilterNotFoundError
        return instance

    async def create(self, user_id: int, data: FilterCreate) -> Filter:
        """Створити фільтр."""
        await self._ensure_interval_allowed(user_id, data.check_interval_seconds)
        if data.is_active:
            await self._ensure_active_slot(user_id)
        instance = Filter(
            user_id=user_id,
            name=data.name,
            params=dump_params(data.params),
            # Копія, а не той самий список: у колонці `text[]` SQLAlchemy не
            # відстежує зміни всередині об'єкта, тож ділити його з Pydantic-
            # моделлю немає жодної користі, лише ризик.
            exclude_words=list(data.exclude_words),
            # `None` їде в колонку як `NULL`, і це «дефолт сервісу», а не «нуль»
            # (див. `app/models/filter.py`).
            price_drop_min_percent=data.price_drop_min_percent,
            price_drop_min_amount=data.price_drop_min_amount,
            listing_max_age_days=data.listing_max_age_days,
            check_interval_seconds=data.check_interval_seconds,
            is_active=data.is_active,
        )
        self._session.add(instance)
        await self._session.commit()
        await self._session.refresh(instance)
        logger.info("Створено фільтр id=%s (user_id=%s)", instance.id, user_id)
        return instance

    async def update(self, user_id: int, filter_id: int, data: FilterUpdate) -> Filter:
        """Замінити редаговані поля фільтра."""
        instance = await self.get_owned(user_id, filter_id)
        await self._ensure_interval_allowed(user_id, data.check_interval_seconds)
        # Ліміт перевіряємо лише коли фільтр саме зараз вмикається: інакше
        # редагування вже активного фільтра впиралося б у власний же слот.
        if data.is_active and not instance.is_active:
            await self._ensure_active_slot(user_id)

        instance.name = data.name
        instance.params = dump_params(data.params)
        # Новий список, а не мутація наявного: `ARRAY` не має mutable-трекінгу,
        # і зміна на місці не долетіла б до UPDATE.
        instance.exclude_words = list(data.exclude_words)
        # PUT: не передане поле означає `None`, тобто «поверни дефолт сервісу».
        instance.price_drop_min_percent = data.price_drop_min_percent
        instance.price_drop_min_amount = data.price_drop_min_amount
        instance.listing_max_age_days = data.listing_max_age_days
        instance.check_interval_seconds = data.check_interval_seconds
        instance.is_active = data.is_active
        await self._session.commit()
        await self._session.refresh(instance)
        return instance

    async def set_active(self, user_id: int, filter_id: int, is_active: bool) -> Filter:
        """Увімкнути/вимкнути фільтр — окрема дія, бо найчастіша."""
        instance = await self.get_owned(user_id, filter_id)
        if instance.is_active == is_active:
            return instance
        if is_active:
            await self._ensure_active_slot(user_id)
        instance.is_active = is_active
        await self._session.commit()
        await self._session.refresh(instance)
        return instance

    async def delete(self, user_id: int, filter_id: int) -> None:
        """Видалити фільтр разом з його збігами й сповіщеннями (FK CASCADE)."""
        instance = await self.get_owned(user_id, filter_id)
        await self._session.delete(instance)
        await self._session.commit()
        logger.info("Видалено фільтр id=%s (user_id=%s)", filter_id, user_id)

    async def count_active(self, user_id: int) -> int:
        """Скільки активних фільтрів зараз у користувача."""
        total = await self._session.scalar(
            select(func.count())
            .select_from(Filter)
            .where(Filter.user_id == user_id, Filter.is_active.is_(True))
        )
        return int(total or 0)

    async def _limits_for(self, user_id: int) -> PlanLimits:
        """Числа полиці, на якій сидить власник.

        Окремий запит саме за колонкою `plan`, а не `select(User)`: сервісу
        потрібне одне поле, а тягнути весь рядок означало б покласти
        користувача в identity map сесії й потім гадати, свіжий він там чи ні.

        `None` (користувача не існує) розбирати окремо не треба: сюди ходять
        лише з-під автентифікації або від воркера, який фільтр уже прочитав, —
        а `resolve()` на невідомому значенні fail-open повертає `paid`, тобто
        «як досі». Вигадувати помилку там, де в найгіршому разі людина
        отримає свої звичні ліміти, немає сенсу.
        """
        plan = await self._session.scalar(select(User.plan).where(User.id == user_id))
        return PlanLimits.resolve(plan or DEFAULT_PLAN)

    async def _ensure_active_slot(self, user_id: int) -> None:
        limit = (await self._limits_for(user_id)).max_active_filters
        if await self.count_active(user_id) >= limit:
            raise ActiveFilterLimitError(limit)

    async def _ensure_interval_allowed(self, user_id: int, interval_seconds: int) -> None:
        """Полиця дозволяє ходити в OLX не частіше, ніж каже її поріг.

        Перевіряється **завжди**, а не лише коли інтервал змінився: `PUT`
        замінює поля цілком, тож «не змінився» тут не існує як стан. Вимкнений
        фільтр перевіряється теж — інакше вимкнути, перевести на 180 с і
        ввімкнути було б обхідним шляхом повз полицю.
        """
        minimum = (await self._limits_for(user_id)).min_check_interval_seconds
        if interval_seconds < minimum:
            raise CheckIntervalTooShortError(minimum)
