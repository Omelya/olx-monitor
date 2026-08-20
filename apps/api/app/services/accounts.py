"""Строк відновлення видаленого акаунта і прибирання прострочених.

Видалення акаунта — м'яке: `users.deleted_at` отримує мітку, а рядок лишається
в базі. Тут живуть дві речі, спільні для всіх, хто про цей строк питає:

* **арифметика вікна** (`restore_deadline`, `is_restorable`) — нею користуються
  і логін, і відновлення, і прибирання. Одна функція замість трьох однакових
  порівнянь: розійшовшись на день, вони дали б «увійти вже не можна, але й
  зареєструватися на цю адресу ще не можна» — стан, з якого людині нема виходу;
* **саме прибирання** (`purge_expired_accounts`) — звичайний `DELETE` по тих,
  у кого строк вийшов.

🔴 **`listings` прибирання не чіпає — і не може.** Оголошення глобальні: один
рядок на весь сервіс незалежно від того, скільком людям він підійшов, і жоден
FK з `listings` на `users` не веде (`docs/schema.md`). Видалення користувача
забирає його фільтри, канали, сповіщення й зв'язки `filter_matches`, але саме
оголошення лишається — його бачать чужі фільтри. Це перевіряє окремий тест
(`tests/test_account_deletion.py`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import User

logger = logging.getLogger(__name__)


def restore_window() -> timedelta:
    """Скільки живе можливість повернути акаунт."""
    return timedelta(days=settings.account_restore_window_days)


def restore_deadline(deleted_at: datetime) -> datetime:
    """Момент, після якого відновлення вже неможливе.

    Мітка з БД може прийти наївною (наприклад, у тестах, які підставляють
    `datetime.utcnow()`), тож часовий пояс проставляється явно: порівнювати
    наївний час з `now(UTC)` — це `TypeError` у найгіршому місці.
    """
    if deleted_at.tzinfo is None:  # pragma: no cover — колонка timestamptz
        deleted_at = deleted_at.replace(tzinfo=UTC)
    return deleted_at + restore_window()


def is_restorable(user: User, *, now: datetime | None = None) -> bool:
    """Чи ще можна повернути цей акаунт входом.

    Живий (`deleted_at IS NULL`) — не «відновлюваний», а просто робочий: цю
    різницю розрізняє викликач, бо відповіді на неї різні.
    """
    if user.deleted_at is None:
        return False
    return (now or datetime.now(UTC)) < restore_deadline(user.deleted_at)


@dataclass(slots=True)
class PurgeReport:
    """Скільки акаунтів прибрано за прохід."""

    purged: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"purged": self.purged}


async def purge_expired_accounts(
    session: AsyncSession, *, limit: int | None = None, now: datetime | None = None
) -> PurgeReport:
    """Видалити назавжди тих, у кого вікно відновлення вже закрилося.

    Пачкою, а не «все, що набралося»: кожен рядок тягне за собою каскад
    (фільтри → їхні збіги й сповіщення → доставки), і прохід, який вирішив
    прибрати десять тисяч акаунтів одразу, тримав би довгу транзакцію на
    таблицях, потрібних воркеру просто зараз. Залишок поїде наступного дня —
    поспішати нікуди, строк уже вийшов.

    Спершу `SELECT` id, потім `DELETE ... WHERE id IN (...)`: `DELETE` з
    `LIMIT` у Postgres немає, а підзапит із `LIMIT` без сортування дав би
    неповторюваний набір між планами. Заразом id потрапляють у лог — після
    незапланованого прибирання це єдиний слід, що саме зникло.
    """
    batch = limit if limit is not None else settings.account_purge_batch_size
    cutoff = (now or datetime.now(UTC)) - restore_window()

    expired = list(
        await session.scalars(
            select(User.id)
            .where(User.deleted_at.is_not(None), User.deleted_at < cutoff)
            .order_by(User.deleted_at)
            .limit(batch)
        )
    )
    if not expired:
        return PurgeReport()

    await session.execute(delete(User).where(User.id.in_(expired)))
    await session.commit()
    logger.info("Прибрано видалених акаунтів: %s (id=%s)", len(expired), expired)
    return PurgeReport(purged=len(expired))
