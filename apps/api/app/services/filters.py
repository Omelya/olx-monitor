"""CRUD фільтрів.

Головне правило модуля: **жоден метод не приймає просто `filter_id`** — лише
пару `(user_id, filter_id)`. Власник входить у `WHERE` кожного запиту, а не
перевіряється окремим `if` після вибірки: забути умову в `WHERE` помітно одразу
(тест червоний), а забути перевірку після — ні.

Чужий фільтр дає **404, а не 403**: 403 підтверджує, що об'єкт існує, і дозволяє
перебором дізнатися, скільки фільтрів у сусіда.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError
from app.models import Filter
from app.schemas.filter import FilterCreate, FilterUpdate, dump_params

logger = logging.getLogger(__name__)


class FilterNotFoundError(NotFoundError):
    """Фільтра немає — або він чужий. Ззовні ці випадки нерозрізненні."""

    code = "filter_not_found"
    message = "Фільтр не знайдено"


class ActiveFilterLimitError(ConflictError):
    """Вичерпано ліміт одночасно активних фільтрів."""

    code = "active_filter_limit_reached"

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"Досягнуто ліміт активних фільтрів ({limit}). "
            "Вимкни або видали якийсь інший, щоб додати новий."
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

    async def _ensure_active_slot(self, user_id: int) -> None:
        limit = settings.max_active_filters_per_user
        if await self.count_active(user_id) >= limit:
            raise ActiveFilterLimitError(limit)
